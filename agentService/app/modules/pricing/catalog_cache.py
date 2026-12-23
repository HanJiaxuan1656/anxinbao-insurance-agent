"""承保规则与定价模板的轻量只读缓存（通用缓存与产品目录缓存已下沉至 infra/cache 与 product/cache）。"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from app.infra.cache import AsyncTTLCache, DEFAULT_CATALOG_TTL_SECONDS, is_cacheable_session
from app.modules.product.cache import (
    CachedProductData,
    clear_product_catalog_cache,
    product_catalog_cache,
)

__all__ = [
    "AsyncTTLCache",
    "CachedPricingSchemaData",
    "CachedProductData",
    "DEFAULT_CATALOG_TTL_SECONDS",
    "clear_catalog_cache",
    "is_cacheable_session",
    "pricing_schemas_cache",
    "product_catalog_cache",
    "underwriting_rules_cache",
]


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


underwriting_rules_cache = AsyncTTLCache()
pricing_schemas_cache = AsyncTTLCache()


def clear_catalog_cache() -> None:
    """清空产品、承保规则与试算模板缓存。"""
    clear_product_catalog_cache()
    underwriting_rules_cache.clear()
    pricing_schemas_cache.clear()
