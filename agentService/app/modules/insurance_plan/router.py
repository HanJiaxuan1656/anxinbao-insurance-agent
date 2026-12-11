from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.schemas import PageResult, Pagination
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


@router.get("", response_model=list[InsurancePlanRead])
async def list_insurance_plans(
    user_id: Annotated[int, Depends(get_current_user_id)],
    service: InsurancePlanService = Depends(get_insurance_plan_service),
) -> list[InsurancePlanRead]:
    """查询当前用户的全部保险方案列表。"""
    return await service.find_plan(user_id=user_id)


@router.get("/page", response_model=PageResult[InsurancePlanRead])
async def list_insurance_plans_paged(
    user_id: Annotated[int, Depends(get_current_user_id)],
    pagination: Pagination,
    service: InsurancePlanService = Depends(get_insurance_plan_service),
) -> PageResult[InsurancePlanRead]:
    """分页查询当前用户的保险方案。"""
    return await service.find_plan_paged(user_id, pagination)


@router.get("/{plan_id}", response_model=InsurancePlanRead)
async def get_insurance_plan(
    plan_id: UUID,
    user_id: Annotated[int, Depends(get_current_user_id)],
    service: InsurancePlanService = Depends(get_insurance_plan_service),
) -> InsurancePlanRead:
    """查询当前用户指定的保险方案详情。"""
    return await service.get_plan(user_id=user_id, plan_id=plan_id)


@router.delete(
    "/{plan_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_insurance_plan(
    plan_id: UUID,
    user_id: Annotated[int, Depends(get_current_user_id)],
    service: InsurancePlanService = Depends(get_insurance_plan_service),
) -> Response:
    """删除当前用户指定的未投保保险方案。"""
    await service.delete_plan_by_id(user_id=user_id, plan_id=plan_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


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
