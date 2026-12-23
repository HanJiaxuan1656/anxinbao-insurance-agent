from collections.abc import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.pagination import LEGACY_LIST_LIMIT, paginate_scalars
from app.common.schemas import PaginationParams
from app.infra.cache import is_cacheable_session
from app.modules.product.cache import CachedProductData, product_catalog_cache
from app.modules.product.models import Product


class ProductRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def find_by_ids(
        self,
        product_ids: Sequence[int],
        *,
        for_update: bool = False,
    ) -> list[Product]:
        if not product_ids:
            return []
        statement = select(Product).where(Product.id.in_(list(product_ids)))
        if for_update:
            statement = statement.with_for_update(read=True)
        return list((await self.session.scalars(statement)).all())

    async def find_by_category(
        self,
        category: str | None = None,
    ) -> list[Product]:
        async def _load() -> list[Product]:
            conditions = [Product.status == "active"]
            if category:
                conditions.append(Product.category == category)

            products = await self.session.scalars(
                select(Product)
                .where(*conditions)
                .order_by(Product.id.asc())
                .limit(LEGACY_LIST_LIMIT)
            )
            return list(products.all())

        if not is_cacheable_session(self.session):
            return await _load()

        async def _load_cached() -> tuple[CachedProductData, ...]:
            rows = await _load()
            return tuple(CachedProductData.from_orm(row) for row in rows)

        cached = await product_catalog_cache.get_or_load(("category", category), _load_cached)
        return [item.to_model() for item in cached]

    async def find_by_category_paged(
        self, category: str | None, pagination: PaginationParams
    ) -> tuple[list[Product], int]:
        conditions = [Product.status == "active"]
        if category:
            conditions.append(Product.category == category)
        statement = (
            select(Product)
            .where(*conditions)
            .order_by(Product.id.asc())
        )
        return await paginate_scalars(self.session, statement, pagination)

    async def find_active_ordered(
        self,
        category: str,
        limit: int | None = None,
    ) -> list[Product]:
        statement = (
            select(Product)
            .where(
                Product.status == "active",
                Product.category == category,
            )
            .order_by(Product.min_premium.asc().nullslast(), Product.id.asc())
        )
        if limit is not None:
            statement = statement.limit(limit)
        return list((await self.session.scalars(statement)).all())
