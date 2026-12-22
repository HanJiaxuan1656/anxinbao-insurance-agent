"""产品目录、承保规则与定价模板的轻量只读缓存（仅作用于 PostgreSQL 运行时）。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import dataclass
from time import monotonic
from typing import Any, TypeVar
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.product.models import Product

T = TypeVar("T")

DEFAULT_CATALOG_TTL_SECONDS = 60.0


@dataclass(frozen=True, slots=True)
class CachedPricingSchemaData:
    """脱离 SQLAlchemy Session 生命周期的只读试算模板快照。"""

    id: UUID
    product_id: int
    scenario: str
    schema_version: str
    schema_json: dict[str, Any]
    status: str

    @classmethod
    def from_orm(cls, row: Any) -> "CachedPricingSchemaData":
        return cls(
            id=row.id,
            product_id=row.product_id,
            scenario=row.scenario,
            schema_version=row.schema_version,
            schema_json=deepcopy(dict(row.schema_json or {})),
            status=row.status,
        )


@dataclass(frozen=True, slots=True)
class CachedProductData:
    """脱离 SQLAlchemy Session 生命周期的只读产品摘要快照。"""

    id: int
    name: str
    clause_name: str
    category: str
    insurer: str
    image_url: str | None
    description: str | None
    min_premium: Any
    max_premium: Any
    target_group: str | None
    highlights: Any
    status: str

    @classmethod
    def from_orm(cls, product: Product) -> "CachedProductData":
        return cls(
            id=product.id,
            name=product.name,
            clause_name=product.clause_name,
            category=product.category,
            insurer=product.insurer,
            image_url=product.image_url,
            description=product.description,
            min_premium=product.min_premium,
            max_premium=product.max_premium,
            target_group=product.target_group,
            highlights=list(product.highlights) if isinstance(product.highlights, list) else product.highlights,
            status=product.status,
        )

    def to_model(self) -> Product:
        return Product(
            id=self.id,
            name=self.name,
            clause_name=self.clause_name,
            category=self.category,
            insurer=self.insurer,
            image_url=self.image_url,
            description=self.description,
            min_premium=self.min_premium,
            max_premium=self.max_premium,
            target_group=self.target_group,
            highlights=list(self.highlights) if isinstance(self.highlights, list) else self.highlights,
            status=self.status,
        )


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


product_catalog_cache = AsyncTTLCache()
underwriting_rules_cache = AsyncTTLCache()
pricing_schemas_cache = AsyncTTLCache()


def clear_catalog_cache() -> None:
    """清空产品、承保规则与试算模板缓存。"""
    product_catalog_cache.clear()
    underwriting_rules_cache.clear()
    pricing_schemas_cache.clear()
