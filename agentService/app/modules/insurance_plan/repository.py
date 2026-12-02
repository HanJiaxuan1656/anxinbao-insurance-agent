from decimal import Decimal
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.insurance_plan.models import (
    InsurancePlan,
    InsurancePlanItem,
)
from app.modules.insurance_plan.schemas import (
    InsurancePlanDelete,
    InsurancePlanCreate,
    InsurancePlanItemRead,
    InsurancePlanRead,
    PersonalProfileRead,
)
from app.modules.product.models import Product
from app.modules.insurance_plan.exceptions import (
    InsurancePlanItemNotFoundError,
    InsurancePlanNotFoundError,
    InvalidPlanProductsError,
)


class InsurancePlanRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def find_valid_products(
        self,
        product_ids: list[int],
        *,
        for_update: bool = False,
    ) -> dict[int, Product]:
        """Share product validation between draft preparation and final saving."""
        statement = select(Product).where(Product.id.in_(product_ids))
        if for_update:
            statement = statement.with_for_update(read=True)
        products = (await self.session.scalars(statement)).all()
        products_by_id = {product.id: product for product in products}
        missing = [product_id for product_id in product_ids if product_id not in products_by_id]
        inactive = [product.id for product in products if product.status != "active"]
        errors = []
        if missing:
            errors.append(f"以下产品不存在：{', '.join(map(str, missing))}")
        if inactive:
            errors.append(f"以下产品已下架或不可推荐：{', '.join(map(str, inactive))}")
        if errors:
            raise InvalidPlanProductsError("；".join(errors) + "。请重新查询候选产品后修正方案。")
        return products_by_id

    async def create(
        self,
        user_id: int,
        data: InsurancePlanCreate,
    ) -> InsurancePlan:
        products_by_id = await self.find_valid_products(
            [item.product_id for item in data.items], for_update=True
        )
        changed = [
            item.product_id
            for item in data.items
            if (item.product_name, item.category) != (
                products_by_id[item.product_id].name,
                products_by_id[item.product_id].category,
            )
        ]
        if changed:
            raise InvalidPlanProductsError(
                f"以下产品的名称或险种已变化：{', '.join(map(str, changed))}。"
                "请重新生成方案草稿并交由用户确认。"
            )

        # 1.计算方案年缴总预算
        item_budgets = [
            item.annual_premium_budget
            for item in data.items
            if item.annual_premium_budget is not None
        ]
        annual_premium_budget = (
            sum(item_budgets, Decimal("0"))
            if item_budgets
            else None
        )

        # 2.保存保险方案
        plan = InsurancePlan(
            user_id=user_id,
            plan_name=data.plan_name,
            summary=data.summary,
            insured_profile=data.insured_profile,
            annual_premium_budget=annual_premium_budget,
            status=data.status,
        )
        self.session.add(plan)
        await self.session.flush()

        # 3.保存方案项
        plan_items = [
            InsurancePlanItem(
                plan_id=plan.id,
                product_id=item.product_id,
                priority=item.priority,
                recommendation_reason=item.recommendation_reason,
                annual_premium_budget=item.annual_premium_budget,
            )
            for item in data.items
        ]
        self.session.add_all(plan_items)
        return plan

    async def delete(
        self, user_id: int, data: InsurancePlanDelete
    ) -> list[UUID]:
        conditions = [InsurancePlan.user_id == user_id]
        if data.plan_id is not None:
            conditions.append(InsurancePlan.id == data.plan_id)

        # 数据库的 ON DELETE CASCADE 同时删除对应方案明细。
        statement = (
            delete(InsurancePlan)
            .where(*conditions)
            .returning(InsurancePlan.id)
        )
        result = await self.session.scalars(statement)
        return list(result.all())

    async def find_profiles(self, user_id: int) -> list[PersonalProfileRead]:
        statement = (
            select(
                InsurancePlan.id.label("plan_id"),
                InsurancePlan.plan_name,
                InsurancePlan.insured_profile,
                InsurancePlan.created_at,
                InsurancePlan.updated_at,
            )
            .where(
                InsurancePlan.user_id == user_id,
                func.jsonb_typeof(InsurancePlan.insured_profile) == "object",
                InsurancePlan.insured_profile != {},
            )
            .order_by(
                InsurancePlan.updated_at.desc(),
                InsurancePlan.created_at.desc(),
                InsurancePlan.id.asc(),
            )
        )
        rows = await self.session.execute(statement)
        return [PersonalProfileRead.model_validate(row) for row in rows.mappings()]

    @staticmethod
    def _to_item_read(item: InsurancePlanItem, product: Product) -> InsurancePlanItemRead:
        return InsurancePlanItemRead(
            id=item.id,
            product_id=item.product_id,
            product_name=product.name,
            category=product.category,
            priority=item.priority,
            recommendation_reason=item.recommendation_reason,
            annual_premium_budget=item.annual_premium_budget,
            status=item.status,
        )

    async def _load_plan_read(self, plan_orm: InsurancePlan) -> InsurancePlanRead:
        rows = (
            await self.session.execute(
                select(InsurancePlanItem, Product)
                .join(Product, Product.id == InsurancePlanItem.product_id)
                .where(InsurancePlanItem.plan_id == plan_orm.id)
                .order_by(InsurancePlanItem.priority)
            )
        ).all()
        items = [self._to_item_read(item, product) for item, product in rows]
        return InsurancePlanRead(
            id=plan_orm.id,
            plan_name=plan_orm.plan_name,
            summary=plan_orm.summary,
            insured_profile=plan_orm.insured_profile,
            annual_premium_budget=plan_orm.annual_premium_budget,
            status=plan_orm.status,
            created_at=plan_orm.created_at,
            updated_at=plan_orm.updated_at,
            items=items,
        )

    async def find_by_id(
        self,
        user_id: int,
        plan_id: UUID,
    ) -> InsurancePlanRead | None:
        plan_orm = await self.session.scalar(
            select(InsurancePlan).where(
                InsurancePlan.id == plan_id,
                InsurancePlan.user_id == user_id,
            )
        )
        if plan_orm is None:
            return None
        return await self._load_plan_read(plan_orm)

    async def mark_item_insured(
        self,
        user_id: int,
        plan_id: UUID,
        item_id: UUID,
    ) -> InsurancePlanItemRead:
        plan_orm = await self.session.scalar(
            select(InsurancePlan)
            .where(
                InsurancePlan.id == plan_id,
                InsurancePlan.user_id == user_id,
            )
            .with_for_update()
        )
        if plan_orm is None:
            raise InsurancePlanNotFoundError

        items = list(
            (
                await self.session.scalars(
                    select(InsurancePlanItem)
                    .where(InsurancePlanItem.plan_id == plan_id)
                    .order_by(InsurancePlanItem.priority)
                    .with_for_update()
                )
            ).all()
        )
        target_item = next((item for item in items if item.id == item_id), None)
        if target_item is None:
            raise InsurancePlanItemNotFoundError

        target_item.status = "insured"
        plan_orm.status = (
            "insured"
            if all(item.status == "insured" for item in items)
            else "applying"
        )
        await self.session.flush()

        product = await self.session.scalar(
            select(Product).where(Product.id == target_item.product_id)
        )
        if product is None:
            raise InvalidPlanProductsError(
                f"方案关联的产品不存在：{target_item.product_id}"
            )
        return self._to_item_read(target_item, product)

    async def find(self, user_id: int) -> list[InsurancePlanRead]:
        plans_orm: list[InsurancePlan] = (
            await self.session.scalars(
                select(InsurancePlan)
                .where(InsurancePlan.user_id == user_id)
                .order_by(InsurancePlan.created_at.desc())
            )
        ).all()

        return [await self._load_plan_read(plan_orm) for plan_orm in plans_orm]
