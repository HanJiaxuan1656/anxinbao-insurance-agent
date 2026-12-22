from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, Literal, NamedTuple
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.pagination import LEGACY_LIST_LIMIT, paginate_scalars
from app.common.schemas import PaginationParams
from app.modules.insurance_plan.models import (
    InsurancePlan,
    InsurancePlanConfirmation,
    InsurancePlanItem,
)
from app.modules.insurance_plan.schemas import (
    InsurancePlanCreate,
    PersonalProfileRead,
)


class LockedPlanItem(NamedTuple):
    plan: InsurancePlan
    item: InsurancePlanItem
    items: list[InsurancePlanItem]

    def set_status(
        self, status: Literal["uninsured", "applying", "insured"]
    ) -> None:
        """在同一方案锁内更新目标明细，并按全部明细重新计算主状态。"""
        self.item.status = status
        statuses = {item.status for item in self.items}
        if statuses == {"insured"}:
            self.plan.status = "insured"
        elif statuses == {"uninsured"}:
            self.plan.status = "uninsured"
        else:
            self.plan.status = "applying"


class InsurancePlanRepository:
    """保险方案单模块仓储，仅操作 insurance_plans / items / confirmations 表。"""

    def __init__(self, session: AsyncSession):
        self.session = session

    async def get_or_create_confirmation(
        self, *, user_id: int, thread_id: UUID, draft_id: UUID
    ) -> tuple[InsurancePlanConfirmation, bool]:
        """同一会话草稿仅允许首次插入回执的事务执行方案写入。"""
        receipt = InsurancePlanConfirmation
        created = await self.session.scalar(
            insert(receipt)
            .values(user_id=user_id, thread_id=thread_id, draft_id=draft_id)
            .on_conflict_do_nothing(
                index_elements=[receipt.thread_id, receipt.draft_id]
            )
            .returning(receipt)
        )
        if created is not None:
            return created, True

        existing = await self.session.execute(
            select(receipt)
            .where(receipt.thread_id == thread_id, receipt.draft_id == draft_id)
            .execution_options(populate_existing=True)
        )
        return existing.scalar_one(), False

    async def create_plan_record(
        self,
        user_id: int,
        data: InsurancePlanCreate,
    ) -> InsurancePlan:
        plan = InsurancePlan(user_id=user_id, status=data.status)
        self.session.add(plan)
        await self.write_contents(plan, data)
        return plan

    async def write_contents(
        self, plan: InsurancePlan, data: InsurancePlanCreate
    ) -> None:
        budgets = [
            item.annual_premium_budget
            for item in data.items
            if item.annual_premium_budget is not None
        ]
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

    async def list_plans_with_items(
        self,
        user_id: int,
        ids: list[UUID] | None = None,
        *,
        lock: bool = False,
    ) -> tuple[list[InsurancePlan], list[InsurancePlanItem]]:
        statement = (
            select(InsurancePlan)
            .where(InsurancePlan.user_id == user_id)
            .order_by(InsurancePlan.id)
        )
        if ids is not None:
            statement = statement.where(InsurancePlan.id.in_(ids))
        if lock:
            statement = statement.with_for_update()
        plans = list(
            (
                await self.session.scalars(
                    statement.execution_options(populate_existing=True)
                )
            ).all()
        )
        if not plans:
            return [], []

        candidate_ids = [plan.id for plan in plans]
        items = list(
            await self.session.scalars(
                select(InsurancePlanItem)
                .where(InsurancePlanItem.plan_id.in_(candidate_ids))
                .execution_options(populate_existing=True)
            )
        )
        return plans, items

    async def lock_plan_item(
        self, user_id: int, plan_id: UUID, item_id: UUID
    ) -> LockedPlanItem | None:
        plan = await self.session.scalar(
            select(InsurancePlan)
            .where(InsurancePlan.id == plan_id, InsurancePlan.user_id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if plan is None:
            return None
        items = list(
            await self.session.scalars(
                select(InsurancePlanItem)
                .where(InsurancePlanItem.plan_id == plan_id)
                .order_by(InsurancePlanItem.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
        )
        target = next((item for item in items if item.id == item_id), None)
        return LockedPlanItem(plan, target, items) if target is not None else None

    async def find_unique_item_link(
        self,
        user_id: int,
        *,
        product_id: int,
        plan_id: UUID | None,
        item_id: UUID | None,
    ) -> tuple[UUID, UUID] | None:
        candidates = await self.session.execute(
            select(InsurancePlanItem.plan_id, InsurancePlanItem.id)
            .join(InsurancePlan, InsurancePlan.id == InsurancePlanItem.plan_id)
            .where(
                InsurancePlan.user_id == user_id,
                InsurancePlanItem.product_id == product_id,
                InsurancePlan.id == plan_id
                if plan_id
                else InsurancePlanItem.id == item_id,
            )
            .limit(2)
        )
        matches = candidates.all()
        if len(matches) != 1:
            return None
        return matches[0][0], matches[0][1]

    async def replace_plan_contents(
        self, plan: InsurancePlan, data: InsurancePlanCreate
    ) -> None:
        await self.session.execute(
            delete(InsurancePlanItem).where(InsurancePlanItem.plan_id == plan.id)
        )
        previous = plan.updated_at
        if previous.tzinfo is None:
            previous = previous.replace(tzinfo=timezone.utc)
        plan.updated_at = max(
            datetime.now(timezone.utc), previous + timedelta(microseconds=1)
        )
        await self.write_contents(plan, data)

    async def delete_by_ids(
        self, user_id: int, deletable_ids: list[UUID]
    ) -> list[UUID]:
        if not deletable_ids:
            return []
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

    async def list_insured_item_profiles(
        self, user_id: int
    ) -> list[tuple[UUID, int, Any]]:
        rows = await self.session.execute(
            select(
                InsurancePlanItem.id,
                InsurancePlanItem.product_id,
                InsurancePlan.insured_profile,
            )
            .join(InsurancePlan, InsurancePlan.id == InsurancePlanItem.plan_id)
            .where(
                InsurancePlan.user_id == user_id,
                InsurancePlanItem.status == "insured",
            )
        )
        return [(row[0], row[1], row[2]) for row in rows.all()]

    async def find_items_for_plans(
        self, plan_ids: list[UUID]
    ) -> list[InsurancePlanItem]:
        if not plan_ids:
            return []
        rows = await self.session.scalars(
            select(InsurancePlanItem)
            .where(InsurancePlanItem.plan_id.in_(plan_ids))
            .order_by(InsurancePlanItem.priority)
        )
        return list(rows.all())

    async def find_by_id_raw(
        self, user_id: int, plan_id: UUID
    ) -> InsurancePlan | None:
        return await self.session.scalar(
            select(InsurancePlan).where(
                InsurancePlan.id == plan_id,
                InsurancePlan.user_id == user_id,
            )
        )

    async def find_raw(self, user_id: int) -> list[InsurancePlan]:
        rows = await self.session.scalars(
            select(InsurancePlan)
            .where(InsurancePlan.user_id == user_id)
            .order_by(InsurancePlan.created_at.desc())
            .limit(LEGACY_LIST_LIMIT)
        )
        return list(rows.all())

    async def find_paged_raw(
        self, user_id: int, pagination: PaginationParams
    ) -> tuple[list[InsurancePlan], int]:
        statement = (
            select(InsurancePlan)
            .where(InsurancePlan.user_id == user_id)
            .order_by(InsurancePlan.created_at.desc(), InsurancePlan.id.desc())
        )
        return await paginate_scalars(self.session, statement, pagination)
