from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from decimal import Decimal

from app.common.pagination import paginate_scalars
from app.common.schemas import PaginationParams
from app.modules.pricing.repository import PricingRepository
from app.modules.product.models import Product


class ProductRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def find_by_category(
        self,
        category: str | None = None,
    ) -> list[Product]:
        # 1.组装查询条件
        # 1.1.默认只查询active状态的产品
        conditions = [Product.status == "active"]
        # 1.2.如果有category，则添加category过滤
        if category:
            conditions.append(Product.category == category)

        # 2.查询产品列表
        products = await self.session.scalars(
            select(Product)
            .where(*conditions)
            .order_by(Product.id.asc())
        )
        return products.all()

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

    async def find_limited_by_category(
            self,
            category: str,
            premium_min: Decimal | None,
            limit: int,
            insured_age: int | None = None,
    ) -> list[Product]:
        conditions = [
            Product.status == "active",
            Product.category == category,
        ]
        if premium_min is not None:
            conditions.append(Product.min_premium < premium_min)

        statement = select(Product).where(*conditions).order_by(
            Product.min_premium.asc().nullslast(), Product.id.asc(),
        )
        if insured_age is None:
            return list((await self.session.scalars(statement.limit(limit))).all())
        products = list((await self.session.scalars(statement)).all())
        eligible = await PricingRepository(self.session).age_eligible_ids(products, insured_age)
        return [p for p in products if p.id in eligible][:limit]