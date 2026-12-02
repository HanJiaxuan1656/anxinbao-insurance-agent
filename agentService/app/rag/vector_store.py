"""Construct and close Milvus clients within an explicit resource scope."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
import inspect

from langchain_community.embeddings import DashScopeEmbeddings
from langchain_milvus import BM25BuiltInFunction, Milvus

from app.core.config import settings


class _FieldSafeMilvus(Milvus):
    """Keep langchain-milvus 0.4.0 output filtering from mutating schema."""

    def _remove_forbidden_fields(self, fields: list[str]) -> list[str]:
        from pymilvus import FunctionType

        # The SDK's _as_list returns the same list for list inputs. Its BM25
        # extend therefore appends sparse fields to self._vector_field on every
        # hybrid query, while search_params retains its original length.
        forbidden = set(self._as_list(self._vector_field))
        for function in self._as_list(self.builtin_func):
            if function.type == FunctionType.BM25:
                forbidden.update(self._as_list(function.output_field_names))
        return [field for field in fields if field not in forbidden]


class _QueryOnlyMilvus(_FieldSafeMilvus):
    """Inspect an existing collection without SDK index/load initialization.

    This controls construction side effects; it is not a database permission
    boundary. Evaluation must only use the resulting client's query methods.
    """

    def _init(
        self,
        embeddings=None,
        metadatas=None,
        partition_names=None,
        replica_number=1,
        timeout=None,
    ) -> None:
        if embeddings is not None or metadatas is not None:
            raise RuntimeError("Query-only initialization cannot ingest documents")
        if not self.client.has_collection(self.collection_name):
            raise RuntimeError(f"RAG collection does not exist: {self.collection_name}")
        self._extract_fields()
        self._create_search_params()
        fields = self._vector_field
        expected = len(fields) if isinstance(fields, list) else 1
        params = self.search_params
        actual = len(params) if isinstance(params, list) else int(bool(params))
        if not self.fields or actual != expected:
            raise RuntimeError("RAG collection is missing required vector index metadata")


def build_embeddings():
    """按 EMBEDDING_PROVIDER 构造向量化客户端。

    切换 provider 会改变稠密向量维度。Milvus collection 首次建表后维度固定，
    必须重建 collection 并从 PDF 重新导入，不能与旧向量混用。
    """
    rag = settings.rag
    provider = (rag.embedding_provider or "").strip()
    if provider == "ollama":
        # 延迟导入：离线回归只注入 langchain_community 的替身，不依赖本地 Ollama SDK。
        from langchain_ollama import OllamaEmbeddings

        return OllamaEmbeddings(
            model=rag.embedding_model,
            base_url=settings.llm.ollama_base_url,
        )
    if provider == "dashscope":
        if not settings.dashscope.api_key:
            raise ValueError("dashscope Embedding 需要 DASHSCOPE_API_KEY")
        return DashScopeEmbeddings(
            model=rag.embedding_model,
            dashscope_api_key=settings.dashscope.api_key,
        )
    raise ValueError(
        f"Embedding 通道只支持 ollama / dashscope，当前为 {provider!r}"
    )


def _register_embedding_cleanup(embeddings, resources: AsyncExitStack) -> None:
    """Register provider HTTP clients so imports do not leak sockets.

    OllamaEmbeddings holds a sync Client and an AsyncClient; only the Milvus
    clients were closed before, leaving an unclosed socket per product.
    """
    for attribute in ("_client", "_async_client"):
        client = getattr(embeddings, attribute, None)
        if client is None:
            continue
        close = getattr(client, "close", None)
        if not callable(close):
            continue
        if inspect.iscoroutinefunction(close):
            resources.push_async_callback(close)
        else:
            resources.callback(close)


async def close_vector_store(vector_store: Milvus) -> None:
    """Close both clients, even if construction or one close operation failed."""
    async with AsyncExitStack() as resources:
        # Read the stored clients without invoking the lazy aclient property.
        client = getattr(vector_store, "_milvus_client", None)
        if client is not None:
            resources.callback(client.close)
        async_client = getattr(vector_store, "_async_milvus_client", None)
        if async_client is not None:
            resources.push_async_callback(async_client.close)


@asynccontextmanager
async def open_vector_store(*, read_only: bool = False) -> AsyncIterator[Milvus]:
    """Own clients; optionally skip all collection/index/load initialization."""
    async with AsyncExitStack() as resources:
        embeddings = build_embeddings()
        _register_embedding_cleanup(embeddings, resources)
        # Keep the instance if SDK initialization fails after opening a client.
        store_type = _QueryOnlyMilvus if read_only else _FieldSafeMilvus
        vector_store = store_type.__new__(store_type)
        resources.push_async_callback(close_vector_store, vector_store)
        store_type.__init__(
            vector_store,
            embedding_function=embeddings,
            collection_name=settings.rag.milvus_collection_name,
            builtin_function=BM25BuiltInFunction(
                analyzer_params={"type": "chinese"}
            ),
            vector_field=["dense", "sparse"],
            connection_args={"uri": settings.rag.milvus_url},
            auto_id=True,
        )
        yield vector_store
