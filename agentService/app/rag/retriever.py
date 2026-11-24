from langchain_milvus import Milvus
from pymilvus import Function, FunctionType

from app.core.config import settings
from app.infra.database import AsyncSessionFactory
from app.rag.models import ParentChunk
from app.rag.repository import ParentChunkRepository
from app.core.logging import get_logger
logger = get_logger(__name__)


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
        logger.info("RAG Retriever 初始化完成✅️")

    def _ensure_schema(self) -> bool:
        """Refresh an initially absent collection after the ingestion CLI creates it."""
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

    async def retrieve(self, query: str, k: int, product_id: int) -> list[ParentChunk]:
        if not self._ensure_schema():
            return []
        # 1.在指定产品内混合检索并重排，得到子块
        child_chunks = await self.vector_store.asimilarity_search(
            query=query,
            k=k,
            fetch_k=10,
            expr=f"product_id == {product_id}",
            reranker=create_reranker(query),
        )

        # 2.提取parent_id，并按照召回顺序去重
        parent_ids = list(
            dict.fromkeys(  # 用dict.fromkeys对parent_id滤重
                child.metadata["parent_id"] for child in child_chunks
            )
        )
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
            for parent in parent_chunks
        }
        # 4.2.按照召回的parent_ids顺序遍历，再到dict中拿到parent
        return [
            parent_chunk_map[parent_id]  # 推导式的结果
            for parent_id in parent_ids  # 推导式数据来源
        ]
