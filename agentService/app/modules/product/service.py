from collections.abc import Sequence

from sqlalchemy.ext.asyncio import AsyncSession

from app.common.schemas import PageResult, PaginationParams
from app.modules.product.models import Product
from app.modules.product.repository import ProductRepository
from app.modules.product.schemas import ProductResponse


class ProductService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.repository = ProductRepository(session)

    async def list_products(
        self,
        category: str | None = None,
    ) -> list[Product]:
        return await self.repository.find_by_category(category)

    async def list_by_ids(
        self,
        product_ids: Sequence[int],
        *,
        for_update: bool = False,
    ) -> list[Product]:
        return await self.repository.find_by_ids(product_ids, for_update=for_update)

    async def list_active_ordered(
        self,
        category: str,
        limit: int | None = None,
    ) -> list[Product]:
        return await self.repository.find_active_ordered(category, limit=limit)

    async def list_products_paged(
        self, category: str | None, pagination: PaginationParams
    ) -> PageResult[ProductResponse]:
        products, total = await self.repository.find_by_category_paged(
            category, pagination
        )
        return PageResult(
            items=[ProductResponse.model_validate(p) for p in products],
            page=pagination.page,
            page_size=pagination.page_size,
            total=total,
        )
