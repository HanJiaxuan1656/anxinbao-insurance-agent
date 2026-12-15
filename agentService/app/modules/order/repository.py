from collections.abc import Iterable
from typing import Any, Literal, NamedTuple
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.pagination import paginate_scalars
from app.common.schemas import PaginationParams
from app.modules.insurance_plan.models import InsurancePlan, InsurancePlanItem
from app.modules.policy.models import Policy
from app.modules.product.models import Product

from .models import Order
from .plan_refs import OrderPlanRefs


class LockedPlanItem(NamedTuple):
    plan: InsurancePlan
    item: InsurancePlanItem
    items: list[InsurancePlanItem]

    def set_status(self, status: Literal["uninsured", "applying", "insured"]) -> None:
        """在同一方案锁内更新目标明细，并按全部明细重新计算主状态。"""
        self.item.status = status
        statuses = {item.status for item in self.items}
        if statuses == {"insured"}:
            self.plan.status = "insured"
        elif statuses == {"uninsured"}:
            self.plan.status = "uninsured"
        else:
            self.plan.status = "applying"


class OrderRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_by_user(self, user_id: int) -> list[Order]:
        result = await self.session.scalars(
            select(Order)
            .where(Order.user_id == user_id)
            .order_by(Order.created_at.desc(), Order.id.desc())
        )
        return list(result.all())

    async def list_by_user_paged(
        self, user_id: int, pagination: PaginationParams
    ) -> tuple[list[Order], int]:
        statement = (
            select(Order)
            .where(Order.user_id == user_id)
            .order_by(Order.created_at.desc(), Order.id.desc())
        )
        return await paginate_scalars(self.session, statement, pagination)

    async def find_owned(
        self, user_id: int, order_id: UUID, *, for_update: bool = False
    ) -> Order | None:
        statement = select(Order).where(Order.id == order_id, Order.user_id == user_id)
        if for_update:
            statement = statement.with_for_update().execution_options(populate_existing=True)
        return await self.session.scalar(statement)

    async def find_by_idempotency_key(self, idempotency_key: str) -> Order | None:
        return await self.session.scalar(
            select(Order)
            .where(Order.idempotency_key == idempotency_key)
            .execution_options(populate_existing=True)
        )

    async def find_other_checkout(
        self, user_id: int, quote_id: UUID, *, exclude_order_id: UUID | None = None,
    ) -> Order | None:
        """直投和方案共用单产品报价，已成交订单继续占用，取消后释放。"""
        statement = select(Order).where(
            Order.user_id == user_id,
            Order.status != "cancelled",
            Order.quote_ids == [quote_id],
        )
        if exclude_order_id is not None:
            statement = statement.where(Order.id != exclude_order_id)
        return await self.session.scalar(statement.limit(1).execution_options(populate_existing=True))

    async def lock_plan_item(
        self, user_id: int, plan_id: UUID, item_id: UUID
    ) -> LockedPlanItem | None:
        # 删除也先锁主方案。先拿到锁的一方提交后，另一方必须重新读取最新状态。
        plan = await self.session.scalar(
            select(InsurancePlan)
            .where(InsurancePlan.id == plan_id, InsurancePlan.user_id == user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if plan is None:
            return None
        items = list(await self.session.scalars(
            select(InsurancePlanItem)
            .where(InsurancePlanItem.plan_id == plan_id)
            .order_by(InsurancePlanItem.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ))
        target = next((item for item in items if item.id == item_id), None)
        return LockedPlanItem(plan, target, items) if target is not None else None

    async def lock_cancellable_item(
        self, user_id: int, refs: OrderPlanRefs
    ) -> LockedPlanItem | None:
        plan_id, item_id = refs.plan_id, refs.item_id
        if refs.conflicting or not (plan_id or item_id) or refs.product_id is None:
            return None
        if plan_id is None or item_id is None:
            # 仅剩一个有效编号时，用明细主键或方案内唯一产品找回另一编号。
            candidates = await self.session.execute(
                select(InsurancePlanItem.plan_id, InsurancePlanItem.id)
                .join(InsurancePlan, InsurancePlan.id == InsurancePlanItem.plan_id)
                .where(
                    InsurancePlan.user_id == user_id,
                    InsurancePlanItem.product_id == refs.product_id,
                    InsurancePlan.id == plan_id if plan_id else InsurancePlanItem.id == item_id,
                ).limit(2)
            )
            matches = candidates.all()
            if len(matches) != 1:
                return None
            plan_id, item_id = matches[0]
        linked = await self.lock_plan_item(user_id, plan_id, item_id)
        return linked if linked and linked.item.product_id == refs.product_id else None

    async def pending_orders_by_plan(
        self, user_id: int, plan_ids: list[UUID], *,
        items: Iterable[InsurancePlanItem] | None = None,
        exclude_order_id: UUID | None = None,
        protect_unresolved: bool = False,
    ) -> dict[UUID, dict[UUID, UUID | None]]:
        """所有可核对的候选都受保护。仅唯一且两处记录一致的明细可恢复支付。"""
        if not plan_ids:
            return {}
        if items is None:
            items = await self.session.scalars(
                select(InsurancePlanItem).where(InsurancePlanItem.plan_id.in_(plan_ids))
            )
        plans = set(plan_ids)
        by_id = {item.id: item for item in items}
        by_product: dict[tuple[UUID, int], set[UUID]] = {}
        for item in by_id.values():
            by_product.setdefault((item.plan_id, item.product_id), set()).add(item.id)
        # 分别筛选两份记录，避免 COALESCE 让坏值遮住有效编号。旧单可能使用大写或无连字符 UUID。
        keys = {"plan_id": [p.hex for p in plans], "plan_item_id": [i.hex for i in by_id]}
        matches = [
            func.lower(func.replace(source[key].as_string(), "-", "")).in_(values)
            for source in (Order.items[0], Order.recommendation_snapshot)
            for key, values in keys.items()
        ]
        matches.append(Order.recommendation_snapshot["plan_name"].as_string().is_not(None))
        statement = select(Order.id, Order.items, Order.recommendation_snapshot).where(
            Order.user_id == user_id, Order.status == "pending_payment", or_(*matches)
        )
        if exclude_order_id is not None:
            statement = statement.where(Order.id != exclude_order_id)

        pending: dict[UUID, dict[UUID, UUID | None]] = {}
        for order_id, order_items, snapshot in await self.session.execute(statement):
            refs = OrderPlanRefs.from_snapshots(order_items, snapshot)
            anchored_items = refs.item_ids.intersection(by_id)
            candidates = set(anchored_items)
            for plan_id in refs.plan_ids.intersection(plans):
                pending.setdefault(plan_id, {})
                # 若该方案没有对应的明细编号锚点，只能用产品缩小范围；重复产品的明细全部保守保护。
                if not any(by_id[item_id].plan_id == plan_id for item_id in anchored_items):
                    candidates.update(by_product.get((plan_id, refs.product_id), set()))

            if refs.linked and not refs.valid and protect_unresolved:
                # 先保护可由明细编号直接定位的项；冲突的方案编号若没有对应明细锚点，则保护该方案所有项。
                impacted_items = set(anchored_items)
                for plan_id in refs.plan_ids.intersection(plans):
                    if not any(by_id[item_id].plan_id == plan_id for item_id in anchored_items):
                        impacted_items.update(
                            item.id for item in by_id.values() if item.plan_id == plan_id
                        )
                # 完全无法定位的旧关联不能让待支付订单绕过删除保护；此时仅能保守保护本次范围。
                if not impacted_items and not refs.plan_ids and not refs.item_ids:
                    impacted_items.update(by_id)
                candidates.update(impacted_items)

            for item_id in candidates:
                item = by_id[item_id]
                orders = pending.setdefault(item.plan_id, {})
                resumable = (
                    refs.valid
                    and refs.plan_id == item.plan_id
                    and refs.item_id == item_id
                    and item.product_id == refs.product_id
                    and item_id not in orders
                )
                # 损坏、冲突或重复订单仍占用可定位的明细，但不能作为续付订单返回。
                orders[item_id] = order_id if resumable else None
        return pending

    async def has_pending_order_for_item(
        self, user_id: int, item: InsurancePlanItem, *, exclude_order_id: UUID | None = None
    ) -> bool:
        pending = await self.pending_orders_by_plan(
            user_id, [item.plan_id], items=[item], exclude_order_id=exclude_order_id,
            protect_unresolved=True,
        )
        return item.id in pending.get(item.plan_id, {})

    async def find_policy_by_application_no(
        self, user_id: int, application_no: str
    ) -> tuple[Policy, Product] | None:
        row = (
            await self.session.execute(
                select(Policy, Product)
                .join(Product, Product.id == Policy.product_id)
                .where(Policy.user_id == user_id, Policy.application_no == application_no)
            )
        ).first()
        if row is None:
            return None
        return row[0], row[1]

    async def insert_order_if_absent(self, **values: Any) -> Order | None:
        """只有请求编号冲突时让并发提交者读取原订单，其他数据库错误照常回滚。"""
        return await self.session.scalar(
            insert(Order)
            .values(**values)
            .on_conflict_do_nothing(index_elements=[Order.idempotency_key])
            .returning(Order)
        )

    async def create_policy(self, policy: Policy) -> Policy:
        self.session.add(policy)
        await self.session.flush()
        return policy
