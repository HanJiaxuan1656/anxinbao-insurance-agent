from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.schemas import PageResult, Pagination
from app.infra.database import get_session
from app.modules.auth.dependencies import get_current_user_id

from app.usecases.factories import build_claim_service

from .schemas import DirectClaimCreate, ClaimRead
from .service import ClaimService

router = APIRouter(prefix="/api/v1/claims", tags=["理赔接口"])


def get_claim_service(
    session: AsyncSession = Depends(get_session),
) -> ClaimService:
    return build_claim_service(session)


@router.get("", response_model=list[ClaimRead])
async def list_claims(
    user_id: Annotated[int, Depends(get_current_user_id)],
    service: ClaimService = Depends(get_claim_service),
) -> list[ClaimRead]:
    """查询当前用户的全部理赔记录。"""
    return await service.list_claims(user_id)


@router.get("/page", response_model=PageResult[ClaimRead])
async def list_claims_paged(
    user_id: Annotated[int, Depends(get_current_user_id)],
    pagination: Pagination,
    service: ClaimService = Depends(get_claim_service),
) -> PageResult[ClaimRead]:
    """分页查询当前用户的理赔记录。"""
    return await service.list_claims_paged(user_id, pagination)


@router.get("/{claim_id}", response_model=ClaimRead)
async def get_claim(
    claim_id: UUID,
    user_id: Annotated[int, Depends(get_current_user_id)],
    service: ClaimService = Depends(get_claim_service),
) -> ClaimRead:
    """查询当前用户指定的理赔详情。"""
    return await service.get_claim(user_id, claim_id)


@router.post("", response_model=ClaimRead, status_code=status.HTTP_201_CREATED)
async def create_claim(
    request: DirectClaimCreate,
    user_id: Annotated[int, Depends(get_current_user_id)],
    service: ClaimService = Depends(get_claim_service),
) -> ClaimRead:
    """演示报案。已到期保单补报时须提供保障期内的出险时间。"""
    return await service.create_claim(user_id, request)
