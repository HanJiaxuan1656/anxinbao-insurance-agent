"""Explicit live-service boundary, imported only by the `run` command."""

from contextlib import AsyncExitStack
from importlib.metadata import version

from .benchmark import run_benchmark


async def run_live(cases, *, modes, k, fetch_k, timeout, on_result):
    # Keep configuration, providers and database imports out of offline commands.
    from app.core.config import settings
    from app.infra.database import close_database
    from app.rag.retriever import ParentChunkRetriever
    from app.rag.vector_store import open_vector_store

    async with AsyncExitStack() as resources:
        resources.push_async_callback(close_database)
        store = await resources.enter_async_context(open_vector_store(read_only=True))
        retriever = ParentChunkRetriever(store)
        metadata = {
            "embedding_provider": settings.rag.embedding_provider,
            "embedding_model": settings.rag.embedding_model,
            "embedding_dim": settings.rag.embedding_dim,
            "reranker_model": settings.rag.reranker_model,
            "collection_name": store.collection_name,
            "packages": {package: version(package) for package in ("langchain-milvus", "pymilvus", "SQLAlchemy")},
            "corpus_version_verified": False,
            "latency_scope": "query embedding + child search/rerank + parent lookup; excludes client initialization",
        }
        rows = await run_benchmark(cases, retriever, modes=modes, k=k, fetch_k=fetch_k,
                                   timeout=timeout, on_result=on_result)
    return rows, metadata
