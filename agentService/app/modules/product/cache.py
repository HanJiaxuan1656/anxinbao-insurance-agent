"""产品目录只读缓存与轻量快照模型（归属 product 模块，消除对 pricing 的反向依赖）。"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.infra.cache import AsyncTTLCache
from app.modules.product.models import Product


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


product_catalog_cache = AsyncTTLCache()


def clear_product_catalog_cache() -> None:
    """清空产品目录进程内缓存。"""
    product_catalog_cache.clear()
