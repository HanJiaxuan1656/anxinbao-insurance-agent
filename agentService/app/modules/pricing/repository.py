from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.pricing.engine import build_schema_read
from app.modules.pricing.exceptions import InvalidPricingParamsError
from app.modules.pricing.terms import product_age_limits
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

    async def age_eligible_ids(self, products: list[Product], age: int) -> set[int]:
        """与试算共用年龄范围，按批次读取模板。出生天数和月数留到核保核对。"""
        eligible = set()
        for product in products:
            limits = product_age_limits(product)
            if limits.minimum <= age <= limits.maximum:
                eligible.add(product.id)
        if not eligible:
            return eligible

        schemas = await self.session.scalars(
            select(ProductPricingSchema)
            .where(
                ProductPricingSchema.product_id.in_(eligible),
                ProductPricingSchema.scenario == "premium_by_coverage",
                ProductPricingSchema.status == "active",
            )
            .order_by(ProductPricingSchema.activated_at.desc(), ProductPricingSchema.created_at.desc())
        )
        by_id = {p.id: p for p in products}
        seen = set()
        for configured in schemas.all():
            pid = configured.product_id
            if pid in seen:
                continue
            seen.add(pid)
            try:
                schema = build_schema_read(by_id[pid], configured)
            except InvalidPricingParamsError:
                eligible.discard(pid)
                continue
            field = next((f for f in schema.fields if f.key == "insured.age"), None)
            if field is None or not field.min <= age <= field.max:
                eligible.discard(pid)
        return eligible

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
        *,
        for_update: bool = False,
    ) -> tuple[PremiumQuote, Product] | None:
        statement = (
            select(PremiumQuote, Product)
            .join(Product, Product.id == PremiumQuote.product_id)
            .where(PremiumQuote.id == quote_id, PremiumQuote.user_id == user_id)
        )
        if for_update:
            # 仅锁这一份报价，不阻塞其他用户试算同一产品。
            statement = statement.with_for_update(of=PremiumQuote).execution_options(populate_existing=True)
        row = (await self.session.execute(statement)).first()
        if row is None:
            return None
        return row[0], row[1]
