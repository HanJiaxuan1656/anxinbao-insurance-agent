from collections import defaultdict
from uuid import UUID

from sqlalchemy import select, tuple_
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
                ProductPricingSchema.id.desc(),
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

        schemas = await self.active_schemas(eligible)
        by_id = {p.id: p for p in products}
        for pid, configured in schemas.items():
            try:
                schema = build_schema_read(by_id[pid], configured)
            except InvalidPricingParamsError:
                eligible.discard(pid)
                continue
            field = next((f for f in schema.fields if f.key == "insured.age"), None)
            if field is None or not field.min <= age <= field.max:
                eligible.discard(pid)
        return eligible

    async def active_schemas(self, ids: set[int]) -> dict[int, ProductPricingSchema]:
        rows = await self.session.scalars(
            select(ProductPricingSchema).where(
                ProductPricingSchema.product_id.in_(ids),
                ProductPricingSchema.scenario == "premium_by_coverage",
                ProductPricingSchema.status == "active",
            ).order_by(ProductPricingSchema.activated_at.desc(), ProductPricingSchema.created_at.desc(),
                       ProductPricingSchema.id.desc())
        )
        schemas = {}
        for row in rows:
            schemas.setdefault(row.product_id, row)
        return schemas

    async def load_rates(
        self, codes: dict[int, str], schema_ids: set[UUID],
    ) -> tuple[
        dict[int, list[RatePlan]], dict[int, list[RateTableItem]],
        dict[tuple[int, UUID], tuple[ProductPricingBinding, InsurerApiAdapter]],
    ]:
        """预算查询和正式报价共用同一批量读取路径，只取所选计划的费率。"""
        plans = defaultdict(list)
        items = defaultdict(list)
        bindings = {}
        for plan in await self.session.scalars(select(RatePlan).where(
            tuple_(RatePlan.product_id, RatePlan.plan_code).in_(list(codes.items())),
            RatePlan.status == "active",
        )):
            plans[plan.product_id].append(plan)
        if plans:
            for item in await self.session.scalars(select(RateTableItem).where(
                tuple_(RateTableItem.product_id, RateTableItem.plan_code).in_(
                    [(pid, codes[pid]) for pid in plans]
                ), RateTableItem.status == "active",
            ).order_by(RateTableItem.id)):
                items[item.product_id].append(item)
        if schema_ids:
            rows = await self.session.execute(
                select(ProductPricingBinding, InsurerApiAdapter)
                .join(InsurerApiAdapter, InsurerApiAdapter.id == ProductPricingBinding.adapter_id)
                .where(ProductPricingBinding.pricing_schema_id.in_(schema_ids),
                       ProductPricingBinding.status == "active", InsurerApiAdapter.status == "active")
                .order_by(ProductPricingBinding.updated_at.desc(), ProductPricingBinding.id.desc())
            )
            for binding, adapter in rows:
                bindings.setdefault((binding.product_id, binding.pricing_schema_id), (binding, adapter))
        return plans, items, bindings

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
