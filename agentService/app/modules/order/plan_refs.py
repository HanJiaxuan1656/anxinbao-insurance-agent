"""订单明细、规范化外键列和推荐快照中的方案关联。异常编号只能用于保护、核对，不能据此出单。"""

from dataclasses import dataclass
from uuid import UUID


@dataclass(frozen=True)
class OrderPlanRefs:
    plan_ids: frozenset[UUID]
    item_ids: frozenset[UUID]
    product_id: int | None
    linked: bool
    malformed: bool

    @classmethod
    def from_snapshots(
        cls,
        order_items: object,
        snapshot: object,
        *,
        plan_id: UUID | None = None,
        plan_item_id: UUID | None = None,
    ) -> "OrderPlanRefs":
        single = (
            isinstance(order_items, list)
            and len(order_items) == 1
            and isinstance(order_items[0], dict)
        )
        first = order_items[0] if single else {}
        product_id = first.get("product_id")
        if type(product_id) is not int or not 0 < product_id < 2**63:
            product_id = None
        malformed = not single or (snapshot is not None and not isinstance(snapshot, dict))
        snapshot = snapshot if isinstance(snapshot, dict) else {}
        sources = (first, snapshot)
        plans: set[UUID] = set()
        items: set[UUID] = set()
        if plan_id is not None:
            plans.add(plan_id)
        if plan_item_id is not None:
            items.add(plan_item_id)

        # 独立投保不写方案字段。编号被清空的关联订单不能降级为独立投保。
        linked = (
            plan_id is not None
            or plan_item_id is not None
            or "plan_name" in snapshot
        )
        complete = plan_id is not None and plan_item_id is not None
        for source in sources:
            linked |= "plan_id" in source or "plan_item_id" in source
            complete |= (
                source.get("plan_id") is not None
                and source.get("plan_item_id") is not None
            )
            for key, target in (("plan_id", plans), ("plan_item_id", items)):
                if key not in source:
                    continue
                raw = source.get(key)
                if not isinstance(raw, str):
                    malformed = True
                    continue
                try:
                    target.add(UUID(raw))
                except ValueError:
                    malformed = True
        # 允许只在一处保存完整关联，不从两份残缺记录拼接投保凭据。
        if linked and not complete:
            malformed = True
        return cls(frozenset(plans), frozenset(items), product_id, linked, malformed)

    @property
    def conflicting(self) -> bool:
        return len(self.plan_ids) > 1 or len(self.item_ids) > 1

    @property
    def plan_id(self) -> UUID | None:
        return next(iter(self.plan_ids)) if len(self.plan_ids) == 1 else None

    @property
    def item_id(self) -> UUID | None:
        return next(iter(self.item_ids)) if len(self.item_ids) == 1 else None

    @property
    def valid(self) -> bool:
        return (
            self.product_id is not None
            and not self.malformed
            and not self.conflicting
        )
