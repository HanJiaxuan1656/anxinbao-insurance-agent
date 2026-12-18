"""RAG runtime resources are acquired explicitly by the application lifespan."""

from __future__ import annotations

from contextlib import AsyncExitStack
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.rag.models import ParentChunk
    from app.rag.retriever import ParentChunkRetriever


class _RetrieverProxy:
    """Keep imports of ``retriever`` valid across initialization and shutdown."""

    def __init__(self) -> None:
        self.target: ParentChunkRetriever | None = None

    async def retrieve(self, query: str, k: int, product_id: int) -> list[ParentChunk]:
        target = self.target
        if target is None:
            raise RuntimeError("RAG 尚未初始化，请先调用 await init_rag()")
        return await target.retrieve(query, k, product_id)


_retriever_proxy = _RetrieverProxy()
retriever = _retriever_proxy
_resources: AsyncExitStack | None = None


async def init_rag() -> ParentChunkRetriever:
    """Initialize query resources once, inside the running application loop."""
    global _resources, retriever
    if _retriever_proxy.target is not None:
        return _retriever_proxy.target

    # Importing app.rag (including from the ingestion CLI) never opens clients.
    from .retriever import ParentChunkRetriever
    from .vector_store import open_vector_store
    # Importing a submodule named retriever sets the package attribute too.
    retriever = _retriever_proxy

    resources = AsyncExitStack()
    try:
        async def _open_store():
            return await resources.enter_async_context(open_vector_store())

        vector_store = await _open_store()
        try:
            target = ParentChunkRetriever(vector_store, store_factory=_open_store)
        except TypeError:
            # 兼容仅接受单参的测试替身
            target = ParentChunkRetriever(vector_store)
    except BaseException:
        await resources.aclose()
        raise

    _resources = resources
    _retriever_proxy.target = target
    return target


async def close_rag() -> None:
    """Await every acquired client, including lazy async Milvus connections."""
    global _resources
    resources, _resources = _resources, None
    _retriever_proxy.target = None
    if resources is not None:
        await resources.aclose()


__all__ = ["retriever", "init_rag", "close_rag"]
