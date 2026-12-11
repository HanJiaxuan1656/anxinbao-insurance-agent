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
    InsurancePlanItemCreate,
    InsurancePlanItemRead,
    InsurancePlanRead,
    PersonalProfileRead,
)
from app.modules.product.models import Product
from app.modules.insurance_plan.exceptions import (
    InsurancePlanItemNotFoundError,
    InsurancePlanNotDeletableError,
    InsurancePlanNotFoundError,
    InvalidPlanProductsError,
)


class InsurancePlanRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def validate_products(
        self,
        data: InsurancePlanCreate,
        *,
        for_update: bool = False,
    ) -> dict[int, Product]:
        """校验方案中每个产品的存在性、在售状态及名称/险种一致性。"""
        product_ids = [item.product_id for item in data.items]
        statement = select(Product).where(Product.id.in_(product_ids))
        if for_update:
            statement = statement.with_for_update(read=True)
        products = (await self.session.scalars(statement)).all()
        products_by_id = {product.id: product for product in products}

        missing = [
            product_id
            for product_id in product_ids
            if product_id not in products_by_id
        ]
        inactive = [
            product.id for product in products if product.status != "active"
        ]
        mismatched = []
        for item in data.items:
            product = products_by_id.get(item.product_id)
            if product is None or product.status != "active":
                continue
            if (
                item.product_name.strip() != product.name.strip()
                or item.category != product.category
            ):
                mismatched.append(
                    f"产品 {item.product_id} 信息不一致"
                    f"（草稿为「{item.product_name}」/{item.category}，"
                    f"实际为「{product.name}」/{product.category}）"
                )

        errors = []
        if missing:
            errors.append(f"以下产品不存在：{', '.join(map(str, missing))}")
        if inactive:
            errors.append(f"以下产品已下架或不可推荐：{', '.join(map(str, inactive))}")
        if mismatched:
            errors.extend(mismatched)
        if errors:
            raise InvalidPlanProductsError(
                "；".join(errors) + "。请重新查询候选产品后修正方案。"
            )
        return products_by_id

    async def create(
        self,
        user_id: int,
        data: InsurancePlanCreate,
    ) -> InsurancePlan:
        await self.validate_products(data, for_update=True)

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
        self,
        user_id: int,
        data: InsurancePlanDelete,
        *,
        require_found: bool = False,
    ) -> tuple[list[UUID], list[UUID]]:
        conditions = [InsurancePlan.user_id == user_id]
        if data.plan_id is not None:
            conditions.append(InsurancePlan.id == data.plan_id)

        plans = list(
            (
                await self.session.scalars(
                    select(InsurancePlan)
                    .where(*conditions)
                    .order_by(InsurancePlan.id)
                    .with_for_update()
                )
            ).all()
        )
        if not plans:
            if require_found and data.plan_id is not None:
                raise InsurancePlanNotFoundError
            return [], []

        candidate_ids = [plan.id for plan in plans]
        protected_item_plan_ids = set(
            (
                await self.session.scalars(
                    select(InsurancePlanItem.plan_id)
                    .where(
                        InsurancePlanItem.plan_id.in_(candidate_ids),
                        InsurancePlanItem.status != "uninsured",
                    )
                    .distinct()
                )
            ).all()
        )

        deletable_ids: list[UUID] = []
        protected_ids: list[UUID] = []
        for plan in plans:
            if plan.status != "uninsured" or plan.id in protected_item_plan_ids:
                protected_ids.append(plan.id)
            else:
                deletable_ids.append(plan.id)

        if data.plan_id is not None and protected_ids:
            raise InsurancePlanNotDeletableError

        if not deletable_ids:
            return [], protected_ids

        # 数据库的 ON DELETE CASCADE 同时删除对应方案明细。
        statement = (
            delete(InsurancePlan)
            .where(
                InsurancePlan.user_id == user_id,
                InsurancePlan.id.in_(deletable_ids),
            )
            .returning(InsurancePlan.id)
        )
        result = await self.session.scalars(statement)
        return list(result.all()), protected_ids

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
            image_url=product.image_url,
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
