"""理赔审核后台路由：支持 X-Agent-Key 与 RBAC 角色鉴权，并记录操作审计流水。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.schemas import PageResult, Pagination
from app.infra.database import get_session
from app.modules.audit.schemas import AgentAuditLogRead, AgentOperator
from app.modules.audit.service import AgentAuditService
from app.modules.auth.dependencies import verify_agent_operator
from app.usecases.factories import build_audit_service, build_claim_service

from .agent_schemas import AgentClaimRead, AgentClaimUpdate, ClaimStatus
from .service import ClaimService

router = APIRouter(prefix="/api/v1/agent/claims", tags=["理赔审核工作台"])
verify_agent_key = verify_agent_operator


def get_agent_claim_service(
    session: AsyncSession = Depends(get_session),
) -> ClaimService:
    return build_claim_service(session)


def get_agent_audit_service(
    session: AsyncSession = Depends(get_session),
) -> AgentAuditService:
    return build_audit_service(session)


@router.get(
    "",
    response_model=list[AgentClaimRead],
    dependencies=[Depends(verify_agent_operator)],
)
async def list_agent_claims(
    status: ClaimStatus | None = Query(default=None),
    service: ClaimService = Depends(get_agent_claim_service),
) -> list[AgentClaimRead]:
    return await service.list_all_claims(status)


@router.get(
    "/page",
    response_model=PageResult[AgentClaimRead],
    dependencies=[Depends(verify_agent_operator)],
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
)
async def update_agent_claim(
    claim_id: UUID,
    payload: AgentClaimUpdate,
    operator: Annotated[AgentOperator, Depends(verify_agent_operator)],
    service: ClaimService = Depends(get_agent_claim_service),
) -> AgentClaimRead:
    return await service.update_claim(claim_id, payload, operator=operator)


@router.get(
    "/{claim_id}/audit-logs",
    response_model=list[AgentAuditLogRead],
    dependencies=[Depends(verify_agent_operator)],
)
async def list_claim_audit_logs(
    claim_id: UUID,
    audit_service: AgentAuditService = Depends(get_agent_audit_service),
) -> list[AgentAuditLogRead]:
    return await audit_service.list_for_entity("claim", claim_id)
