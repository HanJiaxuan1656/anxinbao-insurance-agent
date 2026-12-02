from __future__ import annotations
import json
from collections import Counter
from contextlib import AsyncExitStack
from hashlib import sha256
from pathlib import Path
from types import TracebackType
from uuid import UUID, uuid4

from langchain_core.documents import Document
from langchain_milvus import Milvus
from langchain_text_splitters import (
    RecursiveCharacterTextSplitter,
)
from sqlalchemy import text

from app.core.config import APP_ROOT, settings
from app.infra.database import AsyncSessionFactory, engine
from app.modules.product.models import Product
from app.rag.models import ClauseRevision, ParentChunk
from app.rag.repository import ParentChunkRepository
from app.rag.pdf_provenance import (
    PdfDocument, ORIGINAL_PROVENANCE_VERSION, archived_pdf_path, extract_pdf_pages,
)
from app.rag.vector_store import open_vector_store
from app.core.logging import get_logger
logger = get_logger(__name__)

# 全部导入进程共用同一把事务锁，也保护首次创建 Milvus collection。
INGESTION_LOCK_ID = 0x484D524147


class RAGPipeline:
    """通过 async with 使用，确保同步和异步客户端均被释放。"""

    def __init__(self) -> None:
        self._resources = AsyncExitStack()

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
        cache_dir = settings.rag.cache_dir
        if not cache_dir.is_absolute():
            cache_dir = APP_ROOT / cache_dir
        self._cache_dir = cache_dir

        self._child_splitter = RecursiveCharacterTextSplitter(
            chunk_size=500,
            chunk_overlap=50,
            separators=["\n\n", "\n", "。", "；", ";", "，", ",", ""],
            keep_separator="end",
        )
        logger.info("RAG Pipeline 初始化完成✅️")

    async def ingest(self, product: Product) -> None:
        # Only the text extracted from these exact bytes can become evidence.
        # Whole-document model rewriting is kept out of the publication path.
        source_hash = self._source_hash(product.clause_name)
        original = self._read_source_pages(product.clause_name, expected_sha256=source_hash)
        if self._source_hash(product.clause_name) != source_hash:
            raise ValueError("解析期间条款文件发生变更，停止发布，请重新导入")
        revision_id = uuid4()
        parent_chunks, child_chunks = self._chunk(original, product, revision_id=revision_id)
        if not parent_chunks or not child_chunks:
            raise ValueError(f"产品 {product.id} 的条款未产生有效知识块，停止入库")
        revision = ClauseRevision(
            id=revision_id, product_id=product.id, clause_name=product.clause_name,
            source_sha256=source_hash,
            content_sha256=sha256(json.dumps(
                [(page.number, page.text_sha256) for page in original.pages],
                separators=(",", ":"),
            ).encode("utf-8")).hexdigest(),
            parent_count=len(parent_chunks), child_count=len(child_chunks),
            provenance_version=ORIGINAL_PROVENANCE_VERSION,
            extractor_version=original.extractor_version, page_count=len(original.pages),
        )

        # 锁连接与父块写入使用不同连接，父块先提交且不删除历史快照。
        # 事务锁退出时自动释放，避免 session 锁随连接回到连接池。
        async with engine.begin() as lock_connection:
            await lock_connection.execute(
                text("SELECT pg_advisory_xact_lock(:lock_id)"),
                {"lock_id": INGESTION_LOCK_ID},
            )
            if self._source_hash(product.clause_name) != source_hash:
                raise ValueError("等待入库期间条款文件发生变更，停止发布，请重新导入")
            # Construct after acquiring the lock. Another importer may have
            # created the collection while this process was parsing/waiting.
            async with open_vector_store() as vector_store:
                await self._save_parent_chunks(parent_chunks, revision=revision)
                self._save_child_chunks(product.id, child_chunks, vector_store)
                if self._source_hash(product.clause_name) != source_hash:
                    raise ValueError("向量写入期间条款文件发生变更，停止发布，请重新导入")
                # Long vector writes must not publish a revision whose original
                # archive disappeared or changed after extraction.
                archived_pdf_path(source_hash, cache_dir=getattr(self, "_cache_dir", None))
                # Do not delete vectors on a publication exception: the commit
                # may have succeeded even if its acknowledgement was lost.
                await self._publish_revision(product, revision_id)
                try:
                    self._cleanup_old_vectors(product.id, child_chunks, vector_store)
                except Exception:
                    # Both batches remain safe: every reader filters by the PG
                    # active revision. Publication has already committed.
                    logger.exception("条款版本已生效，旧向量清理失败，可稍后重试", product_id=product.id)

        logger.info(
            "保险产品入库完成",
            product_id=product.id,
            parent_count=len(parent_chunks),
            child_count=len(child_chunks),
            revision_id=str(revision_id),
        )

    @staticmethod
    def _clause_path(clause_name: str) -> Path:
        clause_root = (APP_ROOT / "data" / "raw" / "kb").resolve()
        file_path = (clause_root / clause_name).resolve()
        if not file_path.is_relative_to(clause_root):
            raise ValueError(f"条款文件必须位于 {clause_root} 目录内")
        if not file_path.is_file():
            raise FileNotFoundError(f"条款文件不存在：{file_path}")
        return file_path

    def _source_hash(self, clause_name: str) -> str:
        return sha256(self._clause_path(clause_name).read_bytes()).hexdigest()

    def _read_source_pages(self, clause_name: str, *, expected_sha256: str) -> PdfDocument:
        return extract_pdf_pages(self._clause_path(clause_name),
                                 expected_sha256=expected_sha256, cache_dir=self._cache_dir)

    def _chunk(
        self,
        original: PdfDocument,
        product: Product,
        *, revision_id: UUID,
    ) -> tuple[list[ParentChunk], list[Document]]:
        parent_chunks: list[ParentChunk] = []
        child_chunks: list[Document] = []

        # One parent is one physical page. Neither footers nor an LLM may
        # assign page numbers or rewrite the authoritative content.
        for page in original.pages:
            section_path = [f"PDF 物理第 {page.number} 页"]
            parent = ParentChunk(
                id=uuid4(),
                product_id=product.id,
                revision_id=revision_id,
                clause_name=product.clause_name,
                section_path=section_path,
                content=page.text,
                source_sha256=original.source_sha256, page_number=page.number,
                page_text_sha256=page.text_sha256,
                provenance_version=ORIGINAL_PROVENANCE_VERSION,
                extractor_version=original.extractor_version,
            )
            parent_chunks.append(parent)

            # 子块通过parent_id关联父块
            section = Document(page_content=page.text, metadata={
                "product_id": product.id,
                "parent_id": str(parent.id),
            })
            children = self._child_splitter.split_documents([section])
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
            for parent_id, expected in Counter(
                chunk.metadata["parent_id"] for chunk in child_chunks
            ).items():
                parent_filter = f"product_id == {product_id} and parent_id == {json.dumps(parent_id)}"
                if self._count_vectors(parent_filter, vector_store) != expected:
                    raise RuntimeError(f"产品 {product_id} 的父块向量数量校验失败")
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

    def _cleanup_old_vectors(
        self, product_id: int, child_chunks: list[Document], vector_store: Milvus,
    ) -> None:
        # Only called after the active pointer has committed under the ingestion
        # lock. Readers that raced a version switch return no historical chunks.
        parent_ids = sorted({chunk.metadata["parent_id"] for chunk in child_chunks})
        old_filter = f"product_id == {product_id} and parent_id not in {json.dumps(parent_ids)}"
        self._delete_vectors(old_filter, vector_store)
        if self._count_vectors(old_filter, vector_store) != 0:
            raise RuntimeError(f"产品 {product_id} 仍有旧向量，停止后续导入")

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
        *, revision: ClauseRevision,
    ) -> None:
        async with AsyncSessionFactory() as session:
            async with session.begin():
                repository = ParentChunkRepository(session)
                session.add(revision)
                await session.flush()
                # 父块是不可变历史快照；保留旧块以支持延迟和在途检索。
                # 不能因本次入库失败或旧向量已删除就在线删除父块。
                repository.add_all(parent_chunks)

    async def _publish_revision(self, product: Product, revision_id: UUID) -> None:
        async with AsyncSessionFactory() as session:
            async with session.begin():
                await ParentChunkRepository(session).publish_revision(
                    product.id, revision_id,
                    expected_active_revision_id=product.active_clause_revision_id,
                    clause_name=product.clause_name,
                )

    async def aclose(self) -> None:
        """关闭全部客户端；重复关闭无副作用。"""
        await self._resources.aclose()
