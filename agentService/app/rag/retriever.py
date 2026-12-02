import asyncio
import json
from typing import Literal

from langchain_milvus import Milvus
from pymilvus import Function, FunctionType

from app.core.config import settings
from app.infra.database import AsyncSessionFactory
from app.rag.models import ParentChunk
from app.rag.repository import ParentChunkRepository
from app.core.logging import get_logger
logger = get_logger(__name__)

RetrievalMode = Literal["dense", "bm25", "hybrid", "hybrid_rerank"]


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


class ParentChunkRetriever:

    def __init__(self, vector_store: Milvus):
        self.vector_store = vector_store
        self._schema_ready = bool(vector_store.fields and vector_store.search_params)
        self._schema_lock = asyncio.Lock()
        logger.info("RAG Retriever 初始化完成✅️")

    async def _ensure_schema(self) -> bool:
        """Refresh an initially absent collection after the ingestion CLI creates it."""
        if self._schema_ready:
            return True

        async with self._schema_lock:
            if self._schema_ready:
                return True
            if not self.vector_store.client.has_collection(
                self.vector_store.collection_name
            ):
                return False

            # The SDK only initializes these caches in its constructor/_init.
            # Read metadata only: querying must not race ingestion to create indexes.
            self.vector_store._extract_fields()
            self.vector_store.search_params = None
            self.vector_store._create_search_params()
            params = self.vector_store.search_params
            fields = self.vector_store._vector_field
            expected = len(fields) if isinstance(fields, list) else 1
            actual = len(params) if isinstance(params, list) else int(bool(params))
            self._schema_ready = bool(self.vector_store.fields) and actual == expected
            return self._schema_ready

    async def retrieve(
        self,
        query: str,
        k: int,
        product_id: int,
        *,
        mode: RetrievalMode = "hybrid_rerank",
        fetch_k: int = 10,
    ) -> list[ParentChunk]:
        """Retrieve top-k children, then return their ordered unique parents.

        ``fetch_k`` is the candidate budget per recall channel. The returned
        parent count can be smaller than k; every mode uses the same child
        cutoff before parent deduplication. The default keeps the production
        hybrid/model-rerank path unchanged. Only the active revision is eligible;
        a revision switched during recall may safely produce fewer parents.
        """
        if mode not in ("dense", "bm25", "hybrid", "hybrid_rerank"):
            raise ValueError(f"Unsupported retrieval mode: {mode!r}")
        if (
            type(k) is not int
            or type(fetch_k) is not int
            or not 1 <= k <= fetch_k <= 1000
        ):
            raise ValueError("Retrieval budgets must be integers with 1 <= k <= fetch_k <= 1000")
        if type(product_id) is not int or product_id <= 0:
            raise ValueError("product_id must be a positive integer")

        # Read the active SQL revision before recall so stale/prepared vectors
        # cannot consume the top-k budget. Close SQL before any model/network IO.
        async with AsyncSessionFactory() as session:
            active_parent_ids = await ParentChunkRepository(session).list_active_parent_ids(
                product_id
            )
        if not active_parent_ids:
            return []
        if not await self._ensure_schema():
            return []
        expr = f"product_id == {product_id} and parent_id in {json.dumps(active_parent_ids)}"
        child_parent_ids = await self._retrieve_child_parent_ids(
            query, k, expr, mode=mode, fetch_k=fetch_k,
        )

        # 2.提取parent_id，并按照召回顺序去重
        parent_ids = list(dict.fromkeys(child_parent_ids))
        if not parent_ids:
            return []

        # 3.根据parent_id批量查询父块
        async with AsyncSessionFactory() as session:
            repository = ParentChunkRepository(session)
            # The active revision may have changed while recall was in flight.
            parent_chunks = await repository.list_current_by_ids(parent_ids)

        # 4.按照子块召回顺序组装父文档

        # 4.1.先组装dict[parent_id, parent_chunk]
        parent_chunk_map = {
            str(parent.id): parent
            for parent in parent_chunks
            if parent.product_id == product_id
        }
        # 4.2.按照召回的parent_ids顺序遍历，跳过已不可见的父块避免KeyError
        return [
            parent_chunk_map[parent_id]
            for parent_id in parent_ids
            if parent_id in parent_chunk_map
        ]

    async def _retrieve_child_parent_ids(
        self, query: str, k: int, expr: str, *, mode: RetrievalMode, fetch_k: int,
    ) -> list[str]:
        if mode in ("hybrid", "hybrid_rerank"):
            ranking = (
                {"reranker": create_reranker(query)}
                if mode == "hybrid_rerank"
                # Explicit RRF avoids relying on a server-side default ranker.
                # This public keyword is supported by the pinned SDK version.
                else {"ranker_type": "rrf", "ranker_params": {"k": 60}}
            )
            children = await self.vector_store.asimilarity_search(
                query=query, k=k, fetch_k=fetch_k, expr=expr, **ranking,
                consistency_level="Strong",
            )
            return [child.metadata["parent_id"] for child in children]

        # A dual-vector LangChain store always chooses hybrid search. Use its
        # existing async client for single-channel ablations without mutating
        # the shared store's vector-field/schema state.
        fields = self.vector_store._vector_field
        fields = fields if isinstance(fields, list) else [fields]
        params = self.vector_store.search_params
        params = params if isinstance(params, list) else [params]
        if len(fields) != len(params):
            raise RuntimeError("Vector fields and search parameters do not match")
        params_by_field = dict(zip(fields, params))
        field = "dense" if mode == "dense" else "sparse"
        if field not in params_by_field or params_by_field[field] is None:
            raise RuntimeError(f"Missing search parameters for {field} vector index")
        if mode == "dense":
            embeddings = self.vector_store.embeddings
            if embeddings is None or isinstance(embeddings, list):
                raise RuntimeError("Dense retrieval requires one embedding model")
            search_data = await embeddings.aembed_query(query)
        else:
            search_data = query
        results = await self.vector_store.aclient.search(
            collection_name=self.vector_store.collection_name,
            data=[search_data],
            anns_field=field,
            search_params=params_by_field[field],
            limit=fetch_k,
            filter=expr,
            output_fields=["parent_id", "product_id"],
            timeout=self.vector_store.timeout,
            consistency_level="Strong",
        )
        hits = results[0] if results else []
        return [hit["entity"]["parent_id"] for hit in hits[:k]]
