"""个人中心五类资产聚合统计用例与路由。"""

from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.infra.database import get_session
from app.modules.auth.dependencies import get_current_user_id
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
        policies_total = int(
            await self.session.scalar(
                select(func.count()).select_from(Policy).where(Policy.user_id == user_id)
            )
            or 0
        )
        active_policies_count = int(
            await self.session.scalar(
                select(func.count())
                .select_from(Policy)
                .where(
                    Policy.user_id == user_id,
                    Policy.status == "active",
                    Policy.effective_at <= now,
                    or_(Policy.expires_at.is_(None), Policy.expires_at > now),
                )
            )
            or 0
        )
        orders_total = int(
            await self.session.scalar(
                select(func.count()).select_from(Order).where(Order.user_id == user_id)
            )
            or 0
        )
        plans_total = int(
            await self.session.scalar(
                select(func.count())
                .select_from(InsurancePlan)
                .where(InsurancePlan.user_id == user_id)
            )
            or 0
        )
        claims_total = int(
            await self.session.scalar(
                select(func.count()).select_from(Claim).where(Claim.user_id == user_id)
            )
            or 0
        )
        tickets_total = int(
            await self.session.scalar(
                select(func.count())
                .select_from(HumanHandoffTicket)
                .where(HumanHandoffTicket.user_id == user_id)
            )
            or 0
        )
        open_tickets_count = int(
            await self.session.scalar(
                select(func.count())
                .select_from(HumanHandoffTicket)
                .where(
                    HumanHandoffTicket.user_id == user_id,
                    HumanHandoffTicket.status.not_in(("resolved", "closed")),
                )
            )
            or 0
        )
        return ProfileAssetsSummary(
            policies_total=policies_total,
            active_policies_count=active_policies_count,
            orders_total=orders_total,
            plans_total=plans_total,
            claims_total=claims_total,
            tickets_total=tickets_total,
            open_tickets_count=open_tickets_count,
        )


router = APIRouter(prefix="/api/v1/profile", tags=["个人中心聚合接口"])


def get_profile_assets_usecase(
    session: AsyncSession = Depends(get_session),
) -> ProfileAssetsUseCase:
    return ProfileAssetsUseCase(session)


@router.get("/summary", response_model=ProfileAssetsSummary)
async def get_profile_summary(
    user_id: Annotated[int, Depends(get_current_user_id)],
    usecase: ProfileAssetsUseCase = Depends(get_profile_assets_usecase),
) -> ProfileAssetsSummary:
    """获取当前用户五类个人中心资产的全量聚合统计。"""
    return await usecase.get_summary(user_id)
