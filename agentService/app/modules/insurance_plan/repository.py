import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.pagination import paginate_scalars
from app.common.schemas import PaginationParams
from app.modules.insurance_plan.models import (
    InsurancePlan,
    InsurancePlanConfirmation,
    InsurancePlanItem,
)
from app.modules.insurance_plan.schemas import (
    InsurancePlanDelete,
    InsurancePlanCreate,
    InsurancePlanItemRead,
    InsurancePlanRead,
    PersonalProfileRead,
    PlanChange,
)
from app.modules.order.repository import OrderRepository
from app.modules.product.models import Product
from app.modules.pricing.repository import PricingRepository
from app.modules.insurance_plan.exceptions import (
    InsurancePlanNotDeletableError,
    InsurancePlanNotFoundError,
    InvalidPlanProductsError,
)


def _profile_age(profile: dict) -> int | None:
    """只识别明确的单人周岁，不把月龄、天数或年龄段当作周岁。"""
    ages = set()
    for key in ("age", "insured_age", "年龄", "被保人年龄", "被保险人年龄"):
        raw = profile.get(key)
        if type(raw) is int or (type(raw) is float and raw.is_integer()):
            ages.add(int(raw))
        elif isinstance(raw, str) and (match := re.fullmatch(r"([+-]?\d{1,4})\s*(?:周?岁)?", raw.strip())):
            ages.add(int(match.group(1)))
    if len(ages) > 1 or any(not 0 <= age <= 105 for age in ages):
        raise InvalidPlanProductsError("被保人年龄信息冲突或超出范围，请确认实际周岁")
    return next(iter(ages), None)


class InsurancePlanRepository:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.orders = OrderRepository(session)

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
        age = _profile_age(data.insured_profile)
        if age is not None:
            eligible = await PricingRepository(self.session).age_eligible_ids(products, age)
            excluded = [p.name for p in products if p.id not in eligible]
            if excluded:
                raise InvalidPlanProductsError(
                    f"被保人年龄为 {age} 周岁，不符合以下产品的投保条件：{'、'.join(excluded)}。请按原年龄重新推荐。"
                )
        return products_by_id

    async def get_or_create_confirmation(
        self, *, user_id: int, thread_id: UUID, draft_id: UUID
    ) -> tuple[InsurancePlanConfirmation, bool]:
        """同一会话草稿仅允许首次插入回执的事务执行方案写入。"""
        receipt = InsurancePlanConfirmation
        created = await self.session.scalar(
            insert(receipt)
            .values(user_id=user_id, thread_id=thread_id, draft_id=draft_id)
            .on_conflict_do_nothing(index_elements=[receipt.thread_id, receipt.draft_id])
            .returning(receipt)
        )
        if created is not None:
            return created, True

        # 使用独立语句读取并发事务已提交的结果，包括方案删除后置空的 plan_id。
        existing = await self.session.execute(
            select(receipt)
            .where(receipt.thread_id == thread_id, receipt.draft_id == draft_id)
            .execution_options(populate_existing=True)
        )
        return existing.scalar_one(), False

    async def create(
        self,
        user_id: int,
        data: InsurancePlanCreate,
    ) -> InsurancePlan:
        await self.validate_products(data, for_update=True)

        plan = InsurancePlan(user_id=user_id, status=data.status)
        self.session.add(plan)
        await self._write_contents(plan, data)
        return plan

    async def _write_contents(self, plan: InsurancePlan, data: InsurancePlanCreate) -> None:
        budgets = [item.annual_premium_budget for item in data.items if item.annual_premium_budget is not None]
        plan.plan_name = data.plan_name
        plan.summary = data.summary
        plan.insured_profile = data.insured_profile
        plan.annual_premium_budget = sum(budgets, Decimal(0)) if budgets else None
        await self.session.flush()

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

    async def editable_plans(
        self, user_id: int, ids: list[UUID] | None, *, lock: bool,
    ) -> tuple[list[InsurancePlan], list[UUID]]:
        statement = select(InsurancePlan).where(InsurancePlan.user_id == user_id).order_by(InsurancePlan.id)
        if ids is not None:
            statement = statement.where(InsurancePlan.id.in_(ids))
        if lock:
            statement = statement.with_for_update()
        plans = list((await self.session.scalars(statement.execution_options(populate_existing=True))).all())
        if not plans:
            return [], []

        candidate_ids = [plan.id for plan in plans]
        items = list(await self.session.scalars(
            select(InsurancePlanItem).where(InsurancePlanItem.plan_id.in_(candidate_ids))
            .execution_options(populate_existing=True)
        ))
        protected_plan_ids = {item.plan_id for item in items if item.status != "uninsured"}

        # 旧版下单未同步方案状态，单删与批量删除都要核对实际待支付订单。
        protected_plan_ids.update(
            await self.orders.pending_orders_by_plan(
                user_id, candidate_ids, items=items, protect_unresolved=True
            )
        )
        editable, protected = [], []
        for plan in plans:
            if plan.status != "uninsured" or plan.id in protected_plan_ids:
                protected.append(plan.id)
            else:
                editable.append(plan)
        return editable, protected

    async def apply_change(self, user_id: int, change: PlanChange) -> None:
        versions = {target.id: target.updated_at for target in change.targets}
        plans, protected = await self.editable_plans(user_id, list(versions), lock=True)
        if protected or len(plans) != len(change.targets) or any(
            plan.updated_at != versions[plan.id] for plan in plans
        ):
            raise InsurancePlanNotDeletableError
        if change.operation == "delete":
            await self._delete_ids(user_id, list(versions))
            return

        plan = plans[0]
        data = change.replacement
        assert data is not None
        await self.validate_products(data, for_update=True)
        await self.session.execute(delete(InsurancePlanItem).where(InsurancePlanItem.plan_id == plan.id))
        previous = plan.updated_at
        if previous.tzinfo is None:
            previous = previous.replace(tzinfo=timezone.utc)
        plan.updated_at = max(datetime.now(timezone.utc), previous + timedelta(microseconds=1))
        await self._write_contents(plan, data)

    async def delete(
        self, user_id: int, data: InsurancePlanDelete, *, require_found: bool = False,
    ) -> tuple[list[UUID], list[UUID]]:
        plans, protected_ids = await self.editable_plans(
            user_id, [data.plan_id] if data.plan_id else None, lock=True
        )
        if data.plan_id is not None and protected_ids:
            raise InsurancePlanNotDeletableError
        if not plans:
            if require_found and data.plan_id is not None:
                raise InsurancePlanNotFoundError
            return [], protected_ids
        return await self._delete_ids(user_id, [p.id for p in plans]), protected_ids

    async def _delete_ids(self, user_id: int, deletable_ids: list[UUID]) -> list[UUID]:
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
    def _to_item_read(
        item: InsurancePlanItem, product: Product, pending: dict[UUID, UUID | None]
    ) -> InsurancePlanItemRead:
        resolved_status = (
            "applying" if item.status == "uninsured" and item.id in pending else item.status
        )
        return InsurancePlanItemRead(
            id=item.id,
            product_id=item.product_id,
            product_name=product.name,
            category=product.category,
            image_url=product.image_url,
            priority=item.priority,
            recommendation_reason=item.recommendation_reason,
            annual_premium_budget=item.annual_premium_budget,
            status=resolved_status,
            pending_order_id=pending.get(item.id) if resolved_status == "applying" else None,
        )

    async def _load_plan_reads(
        self, user_id: int, plans: list[InsurancePlan]
    ) -> list[InsurancePlanRead]:
        if not plans:
            return []
        plan_ids = [plan.id for plan in plans]
        rows = await self.session.execute(
            select(InsurancePlanItem, Product)
            .join(Product, Product.id == InsurancePlanItem.product_id)
            .where(InsurancePlanItem.plan_id.in_(plan_ids))
            .order_by(InsurancePlanItem.priority)
        )
        rows = rows.all()
        pending = await self.orders.pending_orders_by_plan(
            user_id, plan_ids, items=(item for item, _ in rows)
        )
        items: dict[UUID, list[InsurancePlanItemRead]] = {pid: [] for pid in plan_ids}
        for item, product in rows:
            items[item.plan_id].append(self._to_item_read(item, product, pending.get(item.plan_id, {})))
        return [
            InsurancePlanRead(
                id=plan.id,
                plan_name=plan.plan_name,
                summary=plan.summary,
                insured_profile=plan.insured_profile,
                annual_premium_budget=plan.annual_premium_budget,
                status="applying" if plan.status == "uninsured" and plan.id in pending else plan.status,
                created_at=plan.created_at,
                updated_at=plan.updated_at,
                items=items[plan.id],
            )
            for plan in plans
        ]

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
        return (await self._load_plan_reads(user_id, [plan_orm]))[0]

    async def find(self, user_id: int) -> list[InsurancePlanRead]:
        plans_orm: list[InsurancePlan] = (
            await self.session.scalars(
                select(InsurancePlan)
                .where(InsurancePlan.user_id == user_id)
                .order_by(InsurancePlan.created_at.desc())
            )
        ).all()

        return await self._load_plan_reads(user_id, plans_orm)

    async def find_paged(
        self, user_id: int, pagination: PaginationParams
    ) -> tuple[list[InsurancePlanRead], int]:
        statement = (
            select(InsurancePlan)
            .where(InsurancePlan.user_id == user_id)
            .order_by(InsurancePlan.created_at.desc(), InsurancePlan.id.desc())
        )
        plans_orm, total = await paginate_scalars(self.session, statement, pagination)
        return await self._load_plan_reads(user_id, plans_orm), total
