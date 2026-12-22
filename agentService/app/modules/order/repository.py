from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.pagination import LEGACY_LIST_LIMIT, paginate_scalars
from app.common.schemas import PaginationParams

from .models import Order
from .plan_refs import OrderPlanRefs


@dataclass(frozen=True)
class PlanItemMeta:
    """跨模块查询待支付订单占用的轻量方案项描述，不携带外部 ORM 模型。"""

    id: UUID
    plan_id: UUID
    product_id: int


class OrderRepository:
    """订单单表仓储，不直接读写或锁定方案、保单、产品表。"""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_by_user(self, user_id: int) -> list[Order]:
        result = await self.session.scalars(
            select(Order)
            .where(Order.user_id == user_id)
            .order_by(Order.created_at.desc(), Order.id.desc())
            .limit(LEGACY_LIST_LIMIT)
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
            statement = statement.with_for_update().execution_options(
                populate_existing=True
            )
        return await self.session.scalar(statement)

    async def find_by_idempotency_key(self, idempotency_key: str) -> Order | None:
        return await self.session.scalar(
            select(Order)
            .where(Order.idempotency_key == idempotency_key)
            .execution_options(populate_existing=True)
        )

    async def find_other_checkout(
        self,
        user_id: int,
        quote_id: UUID,
        *,
        exclude_order_id: UUID | None = None,
    ) -> Order | None:
        """直投和方案共用单产品报价，优先走规范化 quote_id 索引并兼容旧数组列。"""
        statement = select(Order).where(
            Order.user_id == user_id,
            Order.status != "cancelled",
            or_(Order.quote_id == quote_id, Order.quote_ids == [quote_id]),
        )
        if exclude_order_id is not None:
            statement = statement.where(Order.id != exclude_order_id)
        return await self.session.scalar(
            statement.limit(1).execution_options(populate_existing=True)
        )

    async def pending_orders_by_plan(
        self,
        user_id: int,
        plan_ids: list[UUID],
        *,
        items: Iterable[PlanItemMeta] = (),
        exclude_order_id: UUID | None = None,
        protect_unresolved: bool = False,
    ) -> dict[UUID, dict[UUID, UUID | None]]:
        """基于规范化外键列为主、历史 JSONB 快照为辅统计待支付订单对方案项的占用。"""
        if not plan_ids:
            return {}
        plans = set(plan_ids)
        by_id = {item.id: item for item in items}
        by_product: dict[tuple[UUID, int], set[UUID]] = {}
        for item in by_id.values():
            by_product.setdefault((item.plan_id, item.product_id), set()).add(item.id)

        fk_conditions = [Order.plan_id.in_(plans)]
        if by_id:
            fk_conditions.append(Order.plan_item_id.in_(list(by_id)))

        keys = {
            "plan_id": [p.hex for p in plans],
            "plan_item_id": [i.hex for i in by_id],
        }
        legacy_json_matches = [
            func.lower(func.replace(source[key].as_string(), "-", "")).in_(values)
            for source in (Order.items[0], Order.recommendation_snapshot)
            for key, values in keys.items()
            if values
        ]
        legacy_json_matches.append(
            Order.recommendation_snapshot["plan_name"].as_string().is_not(None)
        )
        legacy_condition = and_(
            Order.plan_id.is_(None),
            Order.plan_item_id.is_(None),
            or_(*legacy_json_matches),
        )

        statement = select(
            Order.id,
            Order.plan_id,
            Order.plan_item_id,
            Order.items,
            Order.recommendation_snapshot,
        ).where(
            Order.user_id == user_id,
            Order.status == "pending_payment",
            or_(*fk_conditions, legacy_condition),
        )
        if exclude_order_id is not None:
            statement = statement.where(Order.id != exclude_order_id)

        pending: dict[UUID, dict[UUID, UUID | None]] = {}
        for order_id, col_plan_id, col_item_id, order_items, snapshot in (
            await self.session.execute(statement)
        ):
            refs = OrderPlanRefs.from_snapshots(
                order_items,
                snapshot,
                plan_id=col_plan_id,
                plan_item_id=col_item_id,
            )
            anchored_items = refs.item_ids.intersection(by_id)
            candidates = set(anchored_items)
            for plan_id in refs.plan_ids.intersection(plans):
                pending.setdefault(plan_id, {})
                if not any(
                    by_id[item_id].plan_id == plan_id for item_id in anchored_items
                ):
                    candidates.update(by_product.get((plan_id, refs.product_id), set()))

            if refs.linked and not refs.valid and protect_unresolved:
                impacted_items = set(anchored_items)
                for plan_id in refs.plan_ids.intersection(plans):
                    if not any(
                        by_id[item_id].plan_id == plan_id for item_id in anchored_items
                    ):
                        impacted_items.update(
                            item.id
                            for item in by_id.values()
                            if item.plan_id == plan_id
                        )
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
                orders[item_id] = order_id if resumable else None
        return pending

    async def has_pending_order_for_item(
        self,
        user_id: int,
        item: PlanItemMeta,
        *,
        exclude_order_id: UUID | None = None,
    ) -> bool:
        pending = await self.pending_orders_by_plan(
            user_id,
            [item.plan_id],
            items=[item],
            exclude_order_id=exclude_order_id,
            protect_unresolved=True,
        )
        return item.id in pending.get(item.plan_id, {})

    async def insert_order_if_absent(self, **values: Any) -> Order | None:
        """只有请求编号冲突时让并发提交者读取原订单，其他数据库错误照常回滚。"""
        return await self.session.scalar(
            insert(Order)
            .values(**values)
            .on_conflict_do_nothing(index_elements=[Order.idempotency_key])
            .returning(Order)
        )
