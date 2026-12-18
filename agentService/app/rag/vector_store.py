"""Construct and close Milvus clients within an explicit resource scope."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from langchain_community.embeddings import DashScopeEmbeddings
from langchain_milvus import BM25BuiltInFunction, Milvus

from app.core.config import settings


def _init_vector_store_sync(vector_store: Milvus) -> None:
    """在线程中同步初始化 Milvus 客户端与集合元数据，避免阻塞事件循环。"""
    embeddings = DashScopeEmbeddings(
        model=settings.rag.embedding_model,
        # 向量化固定走百炼，与 CHAT_PROVIDER 无关
        dashscope_api_key=settings.dashscope.api_key,
    )
    Milvus.__init__(
        vector_store,
        embedding_function=embeddings,
        collection_name="insurance_collection",
        builtin_function=BM25BuiltInFunction(
            analyzer_params={"type": "chinese"}
        ),
        vector_field=["dense", "sparse"],
        connection_args={"uri": settings.rag.milvus_url},
        auto_id=True,
    )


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
async def open_vector_store() -> AsyncIterator[Milvus]:
    """Own partial construction and any async client created during later use."""
    # Keep the instance if SDK initialization fails after opening a client.
    vector_store = Milvus.__new__(Milvus)
    try:
        await asyncio.to_thread(_init_vector_store_sync, vector_store)
        yield vector_store
    finally:
        await close_vector_store(vector_store)
