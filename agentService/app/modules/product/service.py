from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.common.schemas import PageResult, PaginationParams
from app.modules.pricing.service import PricingService
from app.modules.product.models import Product
from app.modules.product.repository import ProductRepository
from app.modules.product.schemas import CandidateProduct, CandidateProductQuery, ProductResponse


class ProductService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.repository = ProductRepository(session)

    async def list_products(
        self,
        category: str | None = None,
    ) -> list[Product]:
        return await self.repository.find_by_category(category)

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

    async def list_candidates(
        self,
        categories: list[str],
        premium_min: Decimal | None,
        limit_per_category: int,
        insured_age: int | None = None,
        gender: str | None = None,
        social_security: str | None = None,
    ) -> list[CandidateProduct]:
        query = CandidateProductQuery(
            categories=categories,
            premium_min=premium_min,
            limit_per_category=limit_per_category,
            insured_age=insured_age,
        )
        candidate_products = []

        for category in dict.fromkeys(query.categories):
            if query.premium_min is not None:
                rows = await PricingService(self.session).preview_candidates(
                    list(await self.repository.find_by_category(category)),
                    {"insured.age": insured_age, "insured.gender": gender,
                     "insured.social_security": social_security},
                )
                rows.sort(key=lambda r: (r[2].total_premium, r[0].id))
                eligible = [
                    CandidateProduct.model_validate(p).model_copy(update={
                        "estimated_premium": outcome.total_premium, "pricing_mode": outcome.pricing_mode,
                        "estimate_answers": answers,
                    })
                    for p, answers, outcome in rows if outcome.total_premium <= query.premium_min
                ]
                candidate_products.extend(eligible[:query.limit_per_category])
                continue
            products = await self.repository.find_limited_by_category(
                category=category,
                limit=query.limit_per_category,
                insured_age=query.insured_age,
            )
            candidate_products.extend(CandidateProduct.model_validate(p) for p in products)

        return candidate_products
