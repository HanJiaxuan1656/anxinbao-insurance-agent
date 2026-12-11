"""理赔审核后台路由：复用 X-Agent-Key，不依赖用户登录态。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.schemas import PageResult, Pagination
from app.infra.database import get_session
from app.modules.human_ticket.agent_router import verify_agent_key

from .agent_schemas import AgentClaimRead, AgentClaimUpdate, ClaimStatus
from .service import ClaimService

router = APIRouter(prefix="/api/v1/agent/claims", tags=["理赔审核工作台"])


def get_agent_claim_service(
    session: AsyncSession = Depends(get_session),
) -> ClaimService:
    return ClaimService(session)


@router.get(
    "",
    response_model=list[AgentClaimRead],
    dependencies=[Depends(verify_agent_key)],
)
async def list_agent_claims(
    status: ClaimStatus | None = Query(default=None),
    service: ClaimService = Depends(get_agent_claim_service),
) -> list[AgentClaimRead]:
    return await service.list_all_claims(status)


@router.get(
    "/page",
    response_model=PageResult[AgentClaimRead],
    dependencies=[Depends(verify_agent_key)],
)
async def list_agent_claims_paged(
    pagination: Pagination,
    status: ClaimStatus | None = Query(default=None),
    service: ClaimService = Depends(get_agent_claim_service),
) -> PageResult[AgentClaimRead]:
    return await service.list_all_claims_paged(pagination, status)


@router.patch(
    "/{claim_id}",
    response_model=AgentClaimRead,
    dependencies=[Depends(verify_agent_key)],
)
async def update_agent_claim(
    claim_id: UUID,
    payload: AgentClaimUpdate,
    service: ClaimService = Depends(get_agent_claim_service),
) -> AgentClaimRead:
    return await service.update_claim(claim_id, payload)
