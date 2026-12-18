from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.schemas import PageResult, Pagination
from app.infra.database import get_session
from app.modules.auth.dependencies import get_current_user_id

from app.usecases.factories import build_policy_service

from .schemas import PolicyRead
from .service import PolicyService

router = APIRouter(prefix="/api/v1/policies", tags=["保单接口"])


def get_policy_service(
    session: AsyncSession = Depends(get_session),
) -> PolicyService:
    return build_policy_service(session)


@router.get("", response_model=list[PolicyRead])
async def list_policies(
    user_id: Annotated[int, Depends(get_current_user_id)],
    service: PolicyService = Depends(get_policy_service),
) -> list[PolicyRead]:
    """查询当前用户的全部保单。"""
    return await service.list_policies(user_id)


@router.get("/page", response_model=PageResult[PolicyRead])
async def list_policies_paged(
    user_id: Annotated[int, Depends(get_current_user_id)],
    pagination: Pagination,
    service: PolicyService = Depends(get_policy_service),
) -> PageResult[PolicyRead]:
    """分页查询当前用户的保单。"""
    return await service.list_policies_paged(user_id, pagination)


@router.get("/{policy_id}", response_model=PolicyRead)
async def get_policy(
    policy_id: UUID,
    user_id: Annotated[int, Depends(get_current_user_id)],
    service: PolicyService = Depends(get_policy_service),
) -> PolicyRead:
    """查询当前用户指定的保单详情。"""
    return await service.get_policy(user_id, policy_id)
