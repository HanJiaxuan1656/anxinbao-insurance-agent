import asyncio
import json
from collections.abc import Awaitable, Callable

from langchain_milvus import Milvus
from pymilvus import Function, FunctionType

from app.core.config import settings
from app.core.logging import get_logger
from app.infra.database import AsyncSessionFactory
from app.rag.models import ParentChunk
from app.rag.repository import ParentChunkRepository

logger = get_logger(__name__)
_PARENT_EXPR_BATCH_SIZE = 100


def create_reranker(query: str) -> Function:
    """milvus的reranker function，这里采用ali的重排模型"""
    return Function(
        name="dashscope_semantic_ranker",
        input_field_names=["text"],
        function_type=FunctionType.RERANK,
        params={
            "reranker": "model",
            "provider": "ali",
            "model_name": settings.rag.reranker_model,
            "queries": [query],
            "max_client_batch_size": 5,
        },
    )


def create_rrf_ranker(k: int = 60) -> Function:
    """Milvus 内置 RRF 融合函数，关闭远程语义重排时使用。

    注意：RRF 得分仅由批内排名计算（1/(k+rank)）；当单产品父块超过单批上限
    （100）触发多批查询时，跨批分数不严格可比。长期方案是以单字段版本标识消除分批。
    """
    return Function(
        name="rrf_ranker",
        input_field_names=[],
        function_type=FunctionType.RERANK,
        params={
            "reranker": "rrf",
            "k": k,
        },
    )


def _merge_ranked_parent_ids(
    batch_results: list[list[tuple[object, float | None]]],
    *,
    allowed: set[str],
    limit: int,
) -> list[str]:
    """跨批次按相关性得分降序归并（同一 parent_id 取最高分），避免轮询拼接破坏排序。"""
    best_by_parent: dict[str, tuple[float, int]] = {}
    order = 0
    for batch in batch_results:
        for child, raw_score in batch:
            parent_id = child.metadata["parent_id"]
            if parent_id not in allowed:
                continue
            score = float(raw_score) if raw_score is not None else float("-inf")
            existing = best_by_parent.get(parent_id)
            if existing is None or score > existing[0]:
                best_by_parent[parent_id] = (
                    score,
                    order if existing is None else existing[1],
                )
            order += 1
    ranked = sorted(
        best_by_parent.items(),
        key=lambda item: (-item[1][0], item[1][1]),
    )
    return [parent_id for parent_id, _ in ranked[:limit]]


def _collection_indexes_ready(vector_store: Milvus) -> bool:
    """通过公开 MilvusClient 元数据接口探测集合与向量索引是否就绪，避免触发建索引竞态。"""
    client = vector_store.client
    collection_name = vector_store.collection_name
    if not client.has_collection(collection_name):
        return False
    vector_fields = list(getattr(vector_store, "vector_fields", None) or ("dense", "sparse"))
    return all(
        bool(client.list_indexes(collection_name, field_name=field))
        for field in vector_fields
    )


class ParentChunkRetriever:

    def __init__(
        self,
        vector_store: Milvus,
        *,
        store_factory: Callable[[], Awaitable[Milvus]] | None = None,
    ):
        self.vector_store = vector_store
        self._store_factory = store_factory
        self._schema_ready = bool(
            getattr(vector_store, "fields", None)
            and getattr(vector_store, "search_params", None)
        )
        self._schema_lock = asyncio.Lock()
        logger.info("RAG Retriever 初始化完成")

    async def _ensure_schema(self) -> bool:
        """在集合晚于 API 启动创建时，通过异步元数据探针与公开工厂重建已就绪的 VectorStore。"""
        if self._schema_ready:
            return True

        async with self._schema_lock:
            if self._schema_ready:
                return True
            if not await asyncio.to_thread(_collection_indexes_ready, self.vector_store):
                return False

            if self._store_factory is not None:
                self.vector_store = await self._store_factory()

            self._schema_ready = bool(
                getattr(self.vector_store, "fields", None)
                and getattr(self.vector_store, "search_params", None)
            )
            return self._schema_ready

    async def available(self) -> bool:
        if not self._schema_ready:
            return await self._ensure_schema()
        return await asyncio.to_thread(_collection_indexes_ready, self.vector_store)

    async def retrieve(self, query: str, k: int, product_id: int) -> list[ParentChunk]:
        if not await self._ensure_schema():
            return []
        async with AsyncSessionFactory() as session:
            published = await ParentChunkRepository(session).published_ids(product_id)
        if not published:
            return []
        allowed = set(published)
        fetch_k = max(k * 3, 10)
        enable_rerank = bool(getattr(settings.rag, "enable_rerank", True))
        ranker = create_reranker(query) if enable_rerank else create_rrf_ranker()

        # 1.在指定产品内按批次混合检索（可按配置切换远程重排或内置 RRF），避免超长 parent_id IN 表达式触碰 Milvus 上限。
        batches = [
            published[index : index + _PARENT_EXPR_BATCH_SIZE]
            for index in range(0, len(published), _PARENT_EXPR_BATCH_SIZE)
        ]
        if len(batches) == 1:
            batch_results = [
                await self.vector_store.asimilarity_search_with_score(
                    query=query,
                    k=k,
                    fetch_k=fetch_k,
                    expr=f"product_id == {product_id} and parent_id in {json.dumps(batches[0])}",
                    reranker=ranker,
                )
            ]
        else:
            batch_results = list(
                await asyncio.gather(
                    *(
                        self.vector_store.asimilarity_search_with_score(
                            query=query,
                            k=k,
                            fetch_k=fetch_k,
                            expr=f"product_id == {product_id} and parent_id in {json.dumps(batch)}",
                            reranker=ranker,
                        )
                        for batch in batches
                    )
                )
            )

        # 2.跨批次按相关性得分降序归并并去重截断至 k
        parent_ids = _merge_ranked_parent_ids(batch_results, allowed=allowed, limit=k)
        if not parent_ids:
            return []

        # 3.根据parent_id批量查询父块
        async with AsyncSessionFactory() as session:
            repository = ParentChunkRepository(session)
            parent_chunks = await repository.list_by_ids(parent_ids)

        # 4.按照子块召回顺序组装父文档

        # 4.1.先组装dict[parent_id, parent_chunk]
        parent_chunk_map = {
            str(parent.id): parent
            for parent in parent_chunks if parent.product_id == product_id
        }
        # 4.2.按照召回的parent_ids顺序遍历，跳过已不可见的父块避免KeyError
        return [
            parent_chunk_map[parent_id]
            for parent_id in parent_ids
            if parent_id in parent_chunk_map
        ]
