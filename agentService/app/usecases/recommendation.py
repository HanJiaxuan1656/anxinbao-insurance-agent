"""候选保险产品推荐用例：协调产品目录查询与保费试算筛选。"""

from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.pricing.service import PricingService
from app.modules.product.schemas import CandidateProduct, CandidateProductQuery
from app.modules.product.service import ProductService


class CandidateRecommendationService:
    """按险种、投保年龄、画像及年缴预算筛选候选推荐产品。"""

    def __init__(
        self,
        session: AsyncSession,
        *,
        product_service: ProductService | None = None,
        pricing_service: PricingService | None = None,
    ) -> None:
        self.product_service = product_service or ProductService(session)
        self.pricing_service = pricing_service or PricingService(session)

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
        candidate_products: list[CandidateProduct] = []

        for category in dict.fromkeys(query.categories):
            if query.premium_min is not None:
                all_in_category = await self.product_service.list_products(category)
                rows = await self.pricing_service.preview_candidates(
                    all_in_category,
                    {
                        "insured.age": insured_age,
                        "insured.gender": gender,
                        "insured.social_security": social_security,
                    },
                )
                rows.sort(key=lambda r: (r[2].total_premium, r[0].id))
                eligible = [
                    CandidateProduct.model_validate(product).model_copy(
                        update={
                            "estimated_premium": outcome.total_premium,
                            "pricing_mode": outcome.pricing_mode,
                            "estimate_answers": answers,
                        }
                    )
                    for product, answers, outcome in rows
                    if outcome.total_premium <= query.premium_min
                ]
                candidate_products.extend(eligible[: query.limit_per_category])
                continue

            if query.insured_age is None:
                products = await self.product_service.list_active_ordered(
                    category=category, limit=query.limit_per_category
                )
            else:
                all_ordered = await self.product_service.list_active_ordered(category=category)
                eligible_ids = await self.pricing_service.filter_age_eligible_ids(
                    all_ordered, query.insured_age
                )
                products = [p for p in all_ordered if p.id in eligible_ids][
                    : query.limit_per_category
                ]
            candidate_products.extend(
                CandidateProduct.model_validate(product) for product in products
            )

        return candidate_products
