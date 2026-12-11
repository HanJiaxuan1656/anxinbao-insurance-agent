from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.pricing.models import (
    InsurerApiAdapter,
    PremiumQuote,
    ProductPricingBinding,
    ProductPricingSchema,
    RatePlan,
    RateTableItem,
)
from app.modules.product.models import Product


class PricingRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_active_product(self, product_id: int) -> Product | None:
        return await self.session.scalar(
            select(Product).where(
                Product.id == product_id,
                Product.status == "active",
            )
        )

    async def get_active_pricing_schema(
        self,
        product_id: int,
        scenario: str = "premium_by_coverage",
    ) -> ProductPricingSchema | None:
        return await self.session.scalar(
            select(ProductPricingSchema)
            .where(
                ProductPricingSchema.product_id == product_id,
                ProductPricingSchema.scenario == scenario,
                ProductPricingSchema.status == "active",
            )
            .order_by(
                ProductPricingSchema.activated_at.desc(),
                ProductPricingSchema.created_at.desc(),
            )
            .limit(1)
        )

    async def list_active_rate_plans(self, product_id: int) -> list[RatePlan]:
        return list(
            (
                await self.session.scalars(
                    select(RatePlan).where(
                        RatePlan.product_id == product_id,
                        RatePlan.status == "active",
                    )
                )
            ).all()
        )

    async def list_active_rate_items(
        self,
        product_id: int,
        plan_code: str,
    ) -> list[RateTableItem]:
        return list(
            (
                await self.session.scalars(
                    select(RateTableItem).where(
                        RateTableItem.product_id == product_id,
                        RateTableItem.plan_code == plan_code,
                        RateTableItem.status == "active",
                    )
                )
            ).all()
        )

    async def get_active_binding_with_adapter(
        self,
        product_id: int,
        pricing_schema_id: UUID | None,
    ) -> tuple[ProductPricingBinding, InsurerApiAdapter] | None:
        if pricing_schema_id is None:
            return None
        row = (
            await self.session.execute(
                select(ProductPricingBinding, InsurerApiAdapter)
                .join(
                    InsurerApiAdapter,
                    InsurerApiAdapter.id == ProductPricingBinding.adapter_id,
                )
                .where(
                    ProductPricingBinding.product_id == product_id,
                    ProductPricingBinding.pricing_schema_id == pricing_schema_id,
                    ProductPricingBinding.status == "active",
                    InsurerApiAdapter.status == "active",
                )
                .order_by(ProductPricingBinding.updated_at.desc())
                .limit(1)
            )
        ).first()
        if row is None:
            return None
        return row[0], row[1]

    async def create_quote(self, quote: PremiumQuote) -> PremiumQuote:
        self.session.add(quote)
        await self.session.flush()
        return quote

    async def find_owned_quote(
        self,
        user_id: int,
        quote_id: UUID,
    ) -> tuple[PremiumQuote, Product] | None:
        row = (
            await self.session.execute(
                select(PremiumQuote, Product)
                .join(Product, Product.id == PremiumQuote.product_id)
                .where(
                    PremiumQuote.id == quote_id,
                    PremiumQuote.user_id == user_id,
                )
            )
        ).first()
        if row is None:
            return None
        return row[0], row[1]
