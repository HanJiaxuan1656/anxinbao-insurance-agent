"""通用进程内单飞异步 TTL 缓存及 PostgreSQL 会话判定辅助。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from time import monotonic
from typing import Any, TypeVar

from sqlalchemy.ext.asyncio import AsyncSession

T = TypeVar("T")

DEFAULT_CATALOG_TTL_SECONDS = 60.0


def is_cacheable_session(session: AsyncSession) -> bool:
    """仅在 PostgreSQL 生产引擎会话上启用跨请求缓存，避免离线 SQLite 测试互相污染。"""
    try:
        bind = session.get_bind()
    except Exception:
        return False
    dialect = getattr(bind, "dialect", None)
    return getattr(dialect, "name", None) == "postgresql"


class AsyncTTLCache:
    """带单飞防击穿锁的进程内只读 TTL 缓存。"""

    def __init__(
        self,
        ttl_seconds: float = DEFAULT_CATALOG_TTL_SECONDS,
        max_entries: int = 512,
    ) -> None:
        self._ttl_seconds = ttl_seconds
        self._max_entries = max(1, max_entries)
        self._entries: dict[Any, tuple[float, Any]] = {}
        self._inflight: dict[Any, asyncio.Future[Any]] = {}

    def _evict_if_needed(self, now: float) -> None:
        if len(self._entries) < self._max_entries:
            return
        expired = [k for k, (expires_at, _) in self._entries.items() if expires_at <= now]
        for k in expired:
            self._entries.pop(k, None)
        while len(self._entries) >= self._max_entries:
            oldest_key = min(self._entries, key=lambda k: self._entries[k][0])
            self._entries.pop(oldest_key, None)

    async def get_or_load(
        self,
        key: Any,
        loader: Callable[[], Awaitable[T]],
    ) -> T:
        now = monotonic()
        cached = self._entries.get(key)
        if cached is not None and cached[0] > now:
            return cached[1]

        inflight = self._inflight.get(key)
        if inflight is not None:
            return await asyncio.shield(inflight)

        loop = asyncio.get_running_loop()
        future: asyncio.Future[Any] = loop.create_future()
        self._inflight[key] = future
        try:
            value = await loader()
            write_now = monotonic()
            if key not in self._entries:
                self._evict_if_needed(write_now)
            self._entries[key] = (write_now + self._ttl_seconds, value)
            if not future.done():
                future.set_result(value)
            return value
        except BaseException as exc:
            if not future.done():
                future.set_exception(exc)
            raise
        finally:
            if self._inflight.get(key) is future:
                self._inflight.pop(key, None)

    def clear(self) -> None:
        self._entries.clear()
