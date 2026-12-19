"""个人中心五类资产聚合统计用例。"""

from datetime import datetime, timezone

from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.claim.models import Claim
from app.modules.human_ticket.models import HumanHandoffTicket
from app.modules.insurance_plan.models import InsurancePlan
from app.modules.order.models import Order
from app.modules.policy.models import Policy


class ProfileAssetsSummary(BaseModel):
    """个人中心概览聚合统计：替代首屏全量并发加载，提供精确全量计数。"""

    policies_total: int
    active_policies_count: int
    orders_total: int
    plans_total: int
    claims_total: int
    tickets_total: int
    open_tickets_count: int


class ProfileAssetsUseCase:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def get_summary(self, user_id: int) -> ProfileAssetsSummary:
        now = datetime.now(timezone.utc)
        def counts(model, *extra):
            return select(func.count().label("total"), *extra).where(
                model.user_id == user_id
            ).cte()

        policies = counts(Policy, func.count().filter(
            Policy.status == "active", Policy.effective_at <= now,
            or_(Policy.expires_at.is_(None), Policy.expires_at > now),
        ).label("active"))
        tickets = counts(HumanHandoffTicket, func.count().filter(
            HumanHandoffTicket.status.not_in(("resolved", "closed"))
        ).label("open"))

        def total(model):
            return select(func.count()).where(model.user_id == user_id).scalar_subquery()

        statement = select(
            select(policies.c.total).scalar_subquery().label("policies_total"),
            select(policies.c.active).scalar_subquery().label("active_policies_count"),
            total(Order).label("orders_total"),
            total(InsurancePlan).label("plans_total"),
            total(Claim).label("claims_total"),
            select(tickets.c.total).scalar_subquery().label("tickets_total"),
            select(tickets.c.open).scalar_subquery().label("open_tickets_count"),
        )
        return ProfileAssetsSummary.model_validate((await self.session.execute(statement)).mappings().one())
