from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.infra.database import get_session
from app.modules.auth.dependencies import get_current_user_id
from app.modules.insurance_plan.schemas import (
    InsurancePlanItemRead,
    InsurancePlanRead,
)
from app.modules.insurance_plan.service import InsurancePlanService

router = APIRouter(prefix="/api/v1/insurance-plans", tags=["保险方案接口"])


def get_insurance_plan_service(
    session: AsyncSession = Depends(get_session),
) -> InsurancePlanService:
    return InsurancePlanService(session)


@router.get("/{plan_id}", response_model=InsurancePlanRead)
async def get_insurance_plan(
    plan_id: UUID,
    user_id: Annotated[int, Depends(get_current_user_id)],
    service: InsurancePlanService = Depends(get_insurance_plan_service),
) -> InsurancePlanRead:
    """查询当前用户指定的保险方案详情。"""
    return await service.get_plan(user_id=user_id, plan_id=plan_id)


@router.patch(
    "/{plan_id}/items/{item_id}/insured",
    response_model=InsurancePlanItemRead,
)
async def mark_plan_item_insured(
    plan_id: UUID,
    item_id: UUID,
    user_id: Annotated[int, Depends(get_current_user_id)],
    service: InsurancePlanService = Depends(get_insurance_plan_service),
) -> InsurancePlanItemRead:
    """将方案内指定产品标记为已投保，并同步更新主方案状态。"""
    return await service.mark_item_insured(
        user_id=user_id,
        plan_id=plan_id,
        item_id=item_id,
    )
