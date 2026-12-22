"""独立客服工作台路由：支持 X-Agent-Key 与 RBAC 角色鉴权，并记录操作审计流水。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.schemas import PageResult, Pagination
from app.infra.database import get_session
from app.modules.audit.schemas import AgentAuditLogRead, AgentOperator
from app.modules.audit.service import AgentAuditService
from app.modules.auth.dependencies import verify_agent_operator
from app.usecases.factories import build_audit_service, build_human_ticket_service

from .agent_schemas import (
    AgentTicketRead,
    AgentTicketStatus,
    AgentTicketUpdate,
)
from .service import HumanTicketService

router = APIRouter(prefix="/api/v1/agent/human-tickets", tags=["客服工作台"])
verify_agent_key = verify_agent_operator


def get_agent_ticket_service(
    session: AsyncSession = Depends(get_session),
) -> HumanTicketService:
    return build_human_ticket_service(session)


def get_agent_audit_service(
    session: AsyncSession = Depends(get_session),
) -> AgentAuditService:
    return build_audit_service(session)


@router.get(
    "",
    response_model=list[AgentTicketRead],
    dependencies=[Depends(verify_agent_operator)],
)
async def list_agent_tickets(
    status: AgentTicketStatus | None = Query(default=None),
    service: HumanTicketService = Depends(get_agent_ticket_service),
) -> list[AgentTicketRead]:
    return await service.list_all_tickets(status)


@router.get(
    "/page",
    response_model=PageResult[AgentTicketRead],
    dependencies=[Depends(verify_agent_operator)],
)
async def list_agent_tickets_paged(
    pagination: Pagination,
    status: AgentTicketStatus | None = Query(default=None),
    service: HumanTicketService = Depends(get_agent_ticket_service),
) -> PageResult[AgentTicketRead]:
    return await service.list_all_tickets_paged(pagination, status)


@router.patch(
    "/{ticket_id}",
    response_model=AgentTicketRead,
)
async def update_agent_ticket(
    ticket_id: UUID,
    payload: AgentTicketUpdate,
    operator: Annotated[AgentOperator, Depends(verify_agent_operator)],
    service: HumanTicketService = Depends(get_agent_ticket_service),
) -> AgentTicketRead:
    return await service.update_ticket(ticket_id, payload, operator=operator)


@router.get(
    "/{ticket_id}/audit-logs",
    response_model=list[AgentAuditLogRead],
    dependencies=[Depends(verify_agent_operator)],
)
async def list_ticket_audit_logs(
    ticket_id: UUID,
    audit_service: AgentAuditService = Depends(get_agent_audit_service),
) -> list[AgentAuditLogRead]:
    return await audit_service.list_for_entity("human_ticket", ticket_id)
