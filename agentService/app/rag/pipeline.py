from __future__ import annotations

import asyncio
import hashlib
import json
from collections import Counter
from contextlib import AsyncExitStack
from pathlib import Path
from types import TracebackType
from typing import Any
from uuid import UUID, uuid4

from langchain_core.documents import Document
from langchain_milvus import Milvus
from langchain_text_splitters import (
    MarkdownHeaderTextSplitter,
    RecursiveCharacterTextSplitter,
)
from mineru import MinerU
from sqlalchemy import text

from app.core.config import APP_ROOT, settings
from app.core.llm import build_chat_model, finish_reason_of, register_client_cleanup
from app.infra.database import AsyncSessionFactory, engine
from app.modules.product.models import Product
from app.rag.models import ParentChunk
from app.rag.repository import ParentChunkRepository
from app.rag.vector_store import open_vector_store
from app.core.logging import get_logger
logger = get_logger(__name__)

# 全部导入进程共用同一把事务锁，也保护首次创建 Milvus collection。
INGESTION_LOCK_ID = 0x484D524147
# 解析/切分实现变更且现有参数无法体现时，推进此版本以重建知识库。
PROCESSING_VERSION = "rag-input-v1"
PARSER_VERSION = "mineru-markdown-v1"
CHUNK_HEADERS = [("#", "h1"), ("##", "h2"), ("###", "h3"), ("####", "h4")]
CHUNK_SIZE = 500
CHUNK_OVERLAP = 50
CHUNK_SEPARATORS = ["\n\n", "\n", "。", "；", ";", "，", ",", ""]


MARKDOWN_OPTIMIZATION_PROMPT = """
下面这份 Markdown 文档是从保险条款 PDF 解析得来，由于 PDF 中的各个小节是以表格形式存在，所以解析时出现错乱。你分析内容，帮我转为格式正确的 Markdown，特别是标题编号要正确。
- 标题等级要从 1 级标题开始，逐层增加，目录和文档名不计入标题等级。
- 输出结果中不要包含正文开始之前的部分。
- 输出结果只包含 Markdown 正文，不要解释或代码围栏。
- 不要修改保险条款。
""".strip()


def _source_hash(path: Path) -> str:
    with path.open("rb") as source:
        return hashlib.file_digest(source, "sha256").hexdigest()


def _cache_metadata(source_hash: str, markdown: str) -> dict[str, str]:
    # 嵌入模型由向量清单单独核对，切换嵌入模型不必重做 PDF 解析。
    return {
        "source_sha256": source_hash,
        "optimized_sha256": hashlib.sha256(markdown.strip().encode()).hexdigest(),
        "prompt_sha256": hashlib.sha256(MARKDOWN_OPTIMIZATION_PROMPT.encode()).hexdigest(),
        "parser_version": PARSER_VERSION,
    }


def _atomic_write(path: Path, content: str) -> None:
    payload = content.encode("utf-8")
    # 内容未变化时跳过重写，避免无意义改动 mtime/换行大小导致 Git 误标为已修改。
    try:
        if path.is_file() and path.read_bytes() == payload:
            return
    except OSError:
        pass
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temporary.write_bytes(payload)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


class RAGPipeline:
    """通过 async with 使用，确保同步和异步客户端均被释放。"""

    def __init__(self, *, prefer_optimized: bool | None = None) -> None:
        self._resources = AsyncExitStack()
        self._prefer_optimized = prefer_optimized
        self._mineru: MinerU | None = None
        self._model: Any = None
        self._optimized_dir = APP_ROOT / "data" / "optimized"

    @property
    def prefer_optimized(self) -> bool:
        """是否优先复用已优化 Markdown 缓存（默认 False）。"""
        if self._prefer_optimized is not None:
            return self._prefer_optimized
        rag_settings = getattr(settings, "rag", None)
        return bool(getattr(rag_settings, "prefer_optimized", False))

    async def __aenter__(self) -> RAGPipeline:
        try:
            self._initialize()
        except BaseException:
            # 初始化失败时也能等待异步客户端关闭。
            await self.aclose()
            raise
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> bool | None:
        return await self._resources.__aexit__(exc_type, exc, traceback)

    def _initialize(self) -> None:
        # MinerU 与优化模型均改为按需创建，仅在解析未缓存 PDF 或执行整篇优化时初始化。
        self._mineru = None
        self._model = None

        optimized_dir = settings.rag.optimized_dir
        if not optimized_dir.is_absolute():
            optimized_dir = APP_ROOT / optimized_dir
        self._optimized_dir = optimized_dir

        self._markdown_splitter = MarkdownHeaderTextSplitter(
            headers_to_split_on=CHUNK_HEADERS,
            strip_headers=True,
        )
        self._child_splitter = RecursiveCharacterTextSplitter(
            chunk_size=CHUNK_SIZE,
            chunk_overlap=CHUNK_OVERLAP,
            separators=CHUNK_SEPARATORS,
            keep_separator="end",
        )
        logger.info(
            "RAG Pipeline 初始化完成",
            prefer_optimized=self.prefer_optimized,
        )

    def _get_mineru(self) -> MinerU:
        """按需初始化 MinerU 客户端并校验 MINERU_TOKEN。"""
        if self._mineru is not None:
            return self._mineru
        rag_settings = getattr(settings, "rag", None)
        raw_token = getattr(rag_settings, "mineru_token", None)
        token = raw_token.strip() if isinstance(raw_token, str) else ""
        if not token:
            raise ValueError(
                "解析 PDF 条款需要配置有效的 MINERU_TOKEN；"
                "若仅导入 Markdown 条款或复用已优化缓存（--prefer-optimized），可留空"
            )
        mineru = MinerU(token)
        self._resources.callback(mineru.close)
        self._mineru = mineru
        return mineru

    def _get_model(self):
        """按需初始化整篇条款优化模型并注册客户端清理。"""
        if self._model is not None:
            return self._model
        # 条款整理是唯一需要大输出预算的节点；
        # 工厂内部会按通道把它翻译成 max_tokens 或 num_predict。
        model = build_chat_model(
            settings.llm.clause_provider,
            max_tokens=settings.rag.optimization_max_tokens,
            timeout=float(settings.rag.parse_timeout),
            max_retries=1,
        )
        # 兼容 OpenAI 兼容客户端与原生 Ollama 客户端的字段名
        register_client_cleanup(model, self._resources)
        self._model = model
        return model

    def _source_path(self, clause_name: str) -> Path:
        clause_root = (APP_ROOT / "data" / "kb").resolve()
        file_path = (clause_root / clause_name).resolve()
        if not file_path.is_relative_to(clause_root):
            raise ValueError(f"条款文件必须位于 {clause_root} 目录内")
        if not file_path.is_file():
            raise FileNotFoundError(f"条款文件不存在：{file_path}")
        return file_path

    def _input_hash(self, clause_name: str) -> str:
        """只读输入即可确定版本，完整产品无需再次调用解析或优化服务。"""
        file_path = self._source_path(clause_name)
        rag = settings.rag
        optimizer = None
        if file_path.suffix.lower() != ".md":
            llm = getattr(settings, "llm", None)
            override = getattr(llm, "clause_provider", None)
            provider = (
                override.strip() if override and override.strip()
                else getattr(llm, "provider", None)
            )
            optimizer = {
                "provider": provider,
                "max_tokens": getattr(rag, "optimization_max_tokens", None),
                "prompt": MARKDOWN_OPTIMIZATION_PROMPT,
                "parser_version": PARSER_VERSION,
            }
            if provider == "ollama":
                optimizer.update(
                    model=getattr(llm, "ollama_model", None),
                    base_url=getattr(llm, "ollama_base_url", None),
                    reasoning=getattr(llm, "ollama_reasoning", None),
                )
            elif provider == "dashscope":
                optimizer.update(
                    model=getattr(llm, "dashscope_chat_model", None),
                    base_url=getattr(getattr(settings, "dashscope", None), "base_url", None),
                )
        inputs = {
            "source_sha256": _source_hash(file_path),
            "clause_name": clause_name,
            "processing_version": PROCESSING_VERSION,
            "optimizer": optimizer,
            "embedding_model": rag.embedding_model,
            "chunking": {
                "headers": CHUNK_HEADERS, "strip_headers": True,
                "size": CHUNK_SIZE, "overlap": CHUNK_OVERLAP,
                "separators": CHUNK_SEPARATORS, "keep_separator": "end",
            },
        }
        return hashlib.sha256(json.dumps(
            inputs, sort_keys=True, ensure_ascii=False
        ).encode("utf-8")).hexdigest()

    async def _is_complete(self, connection, store: Milvus, product: Product, input_hash: str) -> bool:
        result = await connection.execute(text("""
            SELECT input_hash, parent_counts FROM rag_ingestion_manifest WHERE product_id = :pid
        """), {'pid': product.id})
        record = result.mappings().first()
        # 升级前的清单缺少输入版本，必须构建一次，不能仅凭旧的输出 hash 跳过。
        if not record or record.get('input_hash') != input_hash:
            return False
        counts = record['parent_counts']
        if not isinstance(counts, dict) or not counts or any(type(n) is not int or n <= 0 for n in counts.values()):
            return False
        try:
            parent_ids = [UUID(key) for key in counts]
        except ValueError:
            return False
        existing = await connection.execute(text("""
            SELECT count(*) FROM parent_chunks WHERE product_id = :pid AND clause_name = :name
              AND id = ANY(CAST(:parent_ids AS uuid[]))
        """), {'pid': product.id, 'name': product.clause_name, 'parent_ids': parent_ids})
        if existing.scalar_one() != len(parent_ids):
            return False
        has_collection = await asyncio.to_thread(
            store.client.has_collection, store.collection_name
        )
        if not has_collection:
            return False
        return await asyncio.to_thread(self._vectors_match, product.id, counts, store)

    def _vectors_match(self, product_id: int, counts: dict[str, int], store: Milvus) -> bool:
        # 总数相同也可能是新旧批次混杂，逐个核对父块的向量数量。
        expr = f'product_id == {product_id}'
        if not counts:
            return False
        actual: Counter[str] = Counter()
        ids = list(counts)
        for offset in range(0, len(ids), 100):
            batch = ids[offset:offset + 100]
            rows = store.client.query(
                collection_name=store.collection_name,
                filter=f'{expr} and parent_id in {json.dumps(batch)}',
                output_fields=['parent_id'], consistency_level='Strong',
            )
            actual.update(row['parent_id'] for row in rows)
        return actual == counts

    def _prepare_chunks(
        self, product: Product
    ) -> tuple[list[ParentChunk], list[Document], str]:
        markdown = self._parse_and_optimize(product.clause_name)
        parent_chunks, child_chunks = self._chunk(markdown, product)
        if not parent_chunks or not child_chunks:
            raise ValueError(f"产品 {product.id} 的条款未产生有效知识块，停止入库")

        # 仅哈希实际用于嵌入的内容，不含每次切分新生成的随机父块编号。
        fingerprint = [product.clause_name, settings.rag.embedding_model, markdown,
                       [chunk.page_content for chunk in child_chunks]]
        digest = hashlib.sha256(json.dumps(fingerprint, ensure_ascii=False).encode('utf-8')).hexdigest()
        return parent_chunks, child_chunks, digest

    async def ingest(self, product: Product, *, resume: bool = False) -> None:
        # 输入 hash 不依赖解析结果，才能在 MinerU/整篇优化之前安全检查完整性。
        input_hash = await asyncio.to_thread(self._input_hash, product.clause_name)
        prepared = None if resume else await asyncio.to_thread(self._prepare_chunks, product)

        # 锁连接与父块写入使用不同连接，父块先提交且不删除历史快照。
        # 事务锁退出时自动释放，避免 session 锁随连接回到连接池。
        async with engine.begin() as lock_connection:
            await lock_connection.execute(
                text("SELECT pg_advisory_xact_lock(:lock_id)"),
                {"lock_id": INGESTION_LOCK_ID},
            )
            # 等待锁时源文件可能已经更新，不能用旧版本替新内容签发清单。
            if await asyncio.to_thread(self._input_hash, product.clause_name) != input_hash:
                raise ValueError(f"条款或处理配置在导入期间已变化，请重新导入：{product.clause_name}")
            async with open_vector_store() as vector_store:
                if resume and await self._is_complete(lock_connection, vector_store, product, input_hash):
                    if await asyncio.to_thread(self._input_hash, product.clause_name) != input_hash:
                        raise ValueError(f"条款或处理配置在校验期间已变化，请重新导入：{product.clause_name}")
                    logger.info('产品条款和向量已完整，跳过导入', product_id=product.id)
                    return
                # resume 的解析也在导入锁内，另一个导入者完成后直接复用清单。
                parent_chunks, child_chunks, digest = (
                    prepared or await asyncio.to_thread(self._prepare_chunks, product)
                )
                if await asyncio.to_thread(self._input_hash, product.clause_name) != input_hash:
                    raise ValueError(f"条款或处理配置在解析期间已变化，请重新导入：{product.clause_name}")
                counts = Counter(chunk.metadata['parent_id'] for chunk in child_chunks)
                await self._save_parent_chunks(parent_chunks)
                await asyncio.to_thread(
                    self._save_child_chunks, product.id, child_chunks, vector_store
                )
                if not await asyncio.to_thread(
                    self._vectors_match, product.id, counts, vector_store
                ):
                    raise RuntimeError(f'产品 {product.id} 的父块与向量不匹配，未标记完成')
                # 只在两侧校验完成后更新清单，清单写入与事务锁一起提交。
                await lock_connection.execute(text("""
                    INSERT INTO rag_ingestion_manifest (product_id, content_hash, input_hash, parent_counts)
                    VALUES (:pid, :content_hash, :input_hash, CAST(:counts AS jsonb))
                    ON CONFLICT (product_id) DO UPDATE SET
                        previous_manifest = to_jsonb(rag_ingestion_manifest) - 'previous_manifest',
                        content_hash = EXCLUDED.content_hash,
                        input_hash = EXCLUDED.input_hash, parent_counts = EXCLUDED.parent_counts,
                        updated_at = clock_timestamp()
                """), {'pid': product.id, 'content_hash': digest, 'input_hash': input_hash,
                         'counts': json.dumps(counts)})

        logger.info(
            "保险产品入库完成",
            product_id=product.id,
            parent_count=len(parent_chunks),
            child_count=len(child_chunks),
        )

    def _optimized_markdown_path(self, source_path: Path) -> Path:
        return self._optimized_dir / f"{source_path.stem}.md"

    def _load_optimized_markdown(self, file_path: Path, source_hash: str) -> str | None:
        """尝试读取已优化 Markdown 缓存；缺失、读取异常或空文件时返回 None 以便回退。"""
        # 持久卷放在独立目录，镜像随代码更新的缓存始终可以参与校验。
        directories = dict.fromkeys((self._optimized_dir, APP_ROOT / "data" / "optimized"))
        for directory in directories:
            cached = self._read_optimized_markdown(directory / f"{file_path.stem}.md", file_path, source_hash)
            if cached is not None:
                return cached
        return None

    def _read_optimized_markdown(self, optimized_path: Path, file_path: Path, source_hash: str) -> str | None:
        if not optimized_path.is_file():
            logger.info(
                "未找到已优化 Markdown 缓存，回退到正常解析与模型优化",
                clause_name=file_path.name,
                optimized_path=str(optimized_path),
            )
            return None
        try:
            cached = optimized_path.read_text(encoding="utf-8").strip()
            metadata = json.loads(optimized_path.with_suffix(".meta.json").read_text(encoding="utf-8"))
            if metadata != _cache_metadata(source_hash, cached):
                logger.info("原条款、优化内容或解析版本已变化，重新解析", clause_name=file_path.name)
                return None
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            logger.warning(
                "读取已优化 Markdown 缓存失败，回退到正常解析与模型优化",
                clause_name=file_path.name,
                optimized_path=str(optimized_path),
                error=str(exc),
            )
            return None
        if not cached:
            logger.warning(
                "已优化 Markdown 缓存内容为空，回退到正常解析与模型优化",
                clause_name=file_path.name,
                optimized_path=str(optimized_path),
            )
            return None
        logger.info(
            "命中已优化 Markdown 缓存，跳过解析与模型优化",
            clause_name=file_path.name,
            optimized_path=str(optimized_path),
            output_chars=len(cached),
        )
        return cached

    def _parse_and_optimize(self, clause_name: str) -> str:
        # 1.校验条款路径位于 data/kb 内且原始文件存在
        file_path = self._source_path(clause_name)
        if file_path.suffix.lower() == ".md":
            # 整篇优化提示词只用于修复 PDF 表格解析错乱。Markdown 条款
            # 由人工按章节编写，直接作为最终正文，避免一次无收益的模型调用。
            markdown = self._extract_markdown(file_path)
            self._save_optimized_markdown(file_path, markdown)
            logger.info(
                "Markdown 条款跳过整篇优化",
                clause_name=clause_name,
                output_chars=len(markdown),
            )
            return markdown
        source_hash = _source_hash(file_path)
        if self.prefer_optimized:
            cached_markdown = self._load_optimized_markdown(file_path, source_hash)
            if cached_markdown is not None:
                return cached_markdown

        markdown = self._extract_markdown(file_path)
        logger.info(
            "开始整篇优化条款",
            clause_name=clause_name,
            input_chars=len(markdown),
            max_tokens=settings.rag.optimization_max_tokens,
        )
        response = self._get_model().invoke(
            [
                {"role": "system", "content": MARKDOWN_OPTIMIZATION_PROMPT},
                {"role": "user", "content": markdown},
            ]
        )
        # 百炼给 finish_reason，Ollama 给 done_reason，取到哪个用哪个
        finish_reason = finish_reason_of(response)
        logger.info(
            "整篇条款模型响应",
            clause_name=clause_name,
            finish_reason=finish_reason,
            usage=response.usage_metadata,
        )
        if finish_reason != "stop":
            raise ValueError(
                f"条款优化未完整结束：{clause_name}，"
                f"finish_reason={finish_reason!r}，停止入库"
            )
        if not isinstance(response.content, str) or not response.content.strip():
            raise ValueError(f"条款优化结果不是有效的 Markdown 正文：{clause_name}")
        optimized_markdown = response.content.strip()
        if _source_hash(file_path) != source_hash:
            raise ValueError(f"条款在解析期间已变化，请重新导入：{clause_name}")
        self._save_optimized_markdown(file_path, optimized_markdown, source_hash)
        return optimized_markdown

    def _save_optimized_markdown(self, source_path: Path, markdown: str, source_hash: str | None = None) -> Path:
        """将已通过完成状态和非空检查的完整 Markdown 原子保存到本地。"""
        output_path = self._optimized_markdown_path(source_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(output_path, markdown)
        if source_hash:
            # 先发布正文，再发布匹配的校验信息。中途失败时下一次校验会拒绝旧缓存。
            metadata = json.dumps(_cache_metadata(source_hash, markdown), indent=2)
            _atomic_write(output_path.with_suffix(".meta.json"), metadata + "\n")

        logger.info(
            "优化后的 Markdown 已保存到本地",
            clause_name=source_path.name,
            output_path=str(output_path),
            output_chars=len(markdown),
        )
        return output_path

    def _extract_markdown(self, file_path: Path) -> str:
        if file_path.suffix.lower() == ".md":
            # 人工编写的 Markdown 条款本身就是结构化正文，无需 MinerU 解析。
            markdown = file_path.read_text(encoding="utf-8").strip()
            if not markdown:
                raise ValueError(f"Markdown 条款内容为空：{file_path.name}")
            logger.info(
                "读取 Markdown 条款",
                clause_name=file_path.name,
                input_chars=len(markdown),
            )
            return markdown

        logger.info("开始解析条款 PDF", clause_name=file_path.name)
        result = self._get_mineru().extract(
            str(file_path), timeout=settings.rag.parse_timeout
        )
        if result.state != "done":
            raise RuntimeError(
                f"条款解析失败：{file_path.name}，state={result.state}，"
                f"code={result.err_code}，error={result.error}"
            )
        if not isinstance(result.markdown, str) or not result.markdown.strip():
            raise ValueError(f"条款解析结果为空：{file_path.name}")
        logger.info(
            "条款 PDF 解析完成",
            clause_name=file_path.name,
            input_chars=len(result.markdown),
        )
        return result.markdown

    def _chunk(
        self,
        markdown: str,
        product: Product,
    ) -> tuple[list[ParentChunk], list[Document]]:
        # 1.按照Markdown标题切分父块
        sections = self._markdown_splitter.split_text(markdown)
        parent_chunks: list[ParentChunk] = []
        child_chunks: list[Document] = []

        # 2.遍历父块，继续切分子块
        for section in sections:
            section_path = list(section.metadata.values())
            parent = ParentChunk(
                id=uuid4(),
                product_id=product.id,
                clause_name=product.clause_name,
                section_path=section_path,
                content=section.page_content,
            )
            parent_chunks.append(parent)

            # 子块通过parent_id关联父块
            section.metadata = {
                "product_id": product.id,
                "parent_id": str(parent.id),
            }
            children = self._child_splitter.split_documents([section])

            # 把章节路径拼接到子块正文中，补充语义上下文
            section_header = "\n".join(section_path) + "\n"
            for child in children:
                child.page_content = section_header + child.page_content
            child_chunks.extend(children)

        return parent_chunks, child_chunks

    def _save_child_chunks(
        self,
        product_id: int,
        child_chunks: list[Document],
        vector_store: Milvus,
    ) -> None:
        parent_ids = sorted({chunk.metadata["parent_id"] for chunk in child_chunks})
        parent_list = json.dumps(parent_ids)
        new_filter = f"product_id == {product_id} and parent_id in {parent_list}"


        # 这批父块的 UUID 均为本次新建，失败补偿只会清理本次新子块。
        # 任何新向量开始可见之前，对应父块已经提交到 PostgreSQL。
        try:
            inserted_ids = vector_store.add_documents(child_chunks)
            if len(inserted_ids) != len(child_chunks):
                raise RuntimeError(f"产品 {product_id} 的向量写入返回数量不完整")
            if self._count_vectors(new_filter, vector_store) != len(child_chunks):
                raise RuntimeError(f"产品 {product_id} 的新向量数量校验失败")
        except BaseException:
            # 插入可能部分成功；清理失败也保留父块，避免悬空引用。
            try:
                if vector_store.client.has_collection(
                    vector_store.collection_name
                ):
                    self._delete_vectors(new_filter, vector_store)
            except Exception:
                logger.exception(
                    "新向量补偿清理失败，旧向量和全部父块已保留，可重试入库",
                    product_id=product_id,
                )
            raise

    def _count_vectors(self, expr: str, vector_store: Milvus) -> int:
        rows = vector_store.client.query(
            collection_name=vector_store.collection_name,
            filter=expr,
            output_fields=["count(*)"],
            consistency_level="Strong",
        )
        if len(rows) != 1 or not isinstance(rows[0].get("count(*)"), int):
            raise RuntimeError("Milvus 未返回有效的向量数量，停止更新知识库")
        return rows[0]["count(*)"]

    def _delete_vectors(self, expr: str, vector_store: Milvus) -> None:
        # LangChain Milvus.delete 会捕获部分服务端异常并返回 False。
        if vector_store.delete(expr=expr) is not True:
            raise RuntimeError("Milvus 向量删除失败，保留全部父块，停止后续导入")

    async def _save_parent_chunks(
        self,
        parent_chunks: list[ParentChunk],
    ) -> None:
        async with AsyncSessionFactory() as session:
            async with session.begin():
                repository = ParentChunkRepository(session)
                # 父块是不可变历史快照；保留旧块以支持延迟和在途检索。
                # 不能因本次入库失败或旧向量已删除就在线删除父块。
                repository.add_all(parent_chunks)

    async def restore_previous(self, product_id: int) -> None:
        """Switch only after checking both stores under the ingestion lock."""
        from app.rag.repository import validated_counts

        async with engine.begin() as conn:
            await conn.execute(text("SELECT pg_advisory_xact_lock(:id)"), {"id": INGESTION_LOCK_ID})
            prior = await conn.scalar(text(
                "SELECT previous_manifest FROM rag_ingestion_manifest WHERE product_id=:pid FOR UPDATE"
            ), {"pid": product_id})
            if not prior or prior.get("product_id") != product_id:
                raise ValueError("无可恢复的历史版本")
            counts = validated_counts(prior["parent_counts"])
            n = await conn.scalar(text("""
                SELECT count(*) FROM parent_chunks WHERE product_id=:pid
                AND id = ANY(CAST(:ids AS uuid[]))
            """), {"pid": product_id, "ids": [UUID(i) for i in counts]})
            if n != len(counts):
                raise ValueError("旧版父块不完整")
            async with open_vector_store() as store:
                if not await asyncio.to_thread(self._vectors_match, product_id, counts, store):
                    raise ValueError("旧版向量不完整")
            await conn.execute(text("""
                UPDATE rag_ingestion_manifest AS m SET
                    previous_manifest=to_jsonb(m) - 'previous_manifest',
                    content_hash=previous_manifest->>'content_hash',
                    input_hash=previous_manifest->>'input_hash',
                    parent_counts=previous_manifest->'parent_counts', updated_at=clock_timestamp()
                WHERE product_id=:pid
            """), {"pid": product_id})

    async def prune_orphan_parents(
        self,
        *,
        older_than_hours: int = 24,
        product_ids: list[int] | None = None,
        preview: bool = False,
    ) -> int:
        """在导入完成后受控清理超过宽限期且不再被清单引用的历史孤儿父块。"""
        async with AsyncSessionFactory() as session:
            async with session.begin():
                repository = ParentChunkRepository(session)
                await session.execute(text("SELECT pg_advisory_xact_lock(:id)"),
                                      {"id": INGESTION_LOCK_ID})
                async def purge(pid, ids):
                    async with open_vector_store() as store:
                        for start in range(0, len(ids), 100):
                            batch = json.dumps([str(i) for i in ids[start:start + 100]])
                            expr = f"product_id == {pid} and parent_id in {batch}"
                            await asyncio.to_thread(self._delete_vectors, expr, store)
                            if await asyncio.to_thread(self._count_vectors, expr, store):
                                raise RuntimeError("旧向量仍存在，保留父块")
                    await session.execute(text("""
                        UPDATE rag_ingestion_manifest SET previous_manifest=NULL WHERE product_id=:pid
                    """), {"pid": pid})

                deleted = await repository.prune_orphan_parents(
                    purge=purge,
                    preview=preview,
                    older_than_hours=older_than_hours,
                    product_ids=product_ids,
                )
        logger.info(
            "孤儿父块清理预览" if preview else "孤儿父块清理完成",
            deleted_count=deleted,
            older_than_hours=older_than_hours,
            product_ids=product_ids,
        )
        return deleted

    async def aclose(self) -> None:
        """关闭全部客户端；重复关闭无副作用。"""
        await self._resources.aclose()
