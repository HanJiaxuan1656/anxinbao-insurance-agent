"""独立客服工作台路由：只认 X-Agent-Key，不依赖任何登录态。"""

import hmac
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.schemas import PageResult, Pagination
from app.core.config import settings
from app.infra.database import get_session

from .agent_schemas import (
    AgentTicketRead,
    AgentTicketStatus,
    AgentTicketUpdate,
)
from .service import HumanTicketService

router = APIRouter(prefix="/api/v1/agent/human-tickets", tags=["客服工作台"])


def get_agent_ticket_service(
    session: AsyncSession = Depends(get_session),
) -> HumanTicketService:
    return HumanTicketService(session)


def verify_agent_key(
    x_agent_key: Annotated[str | None, Header(alias="X-Agent-Key")] = None,
) -> None:
    """未配置密钥时直接禁用接口，避免默认放开全量未脱敏工单。"""
    configured = settings.agent.ticket_key
    if not configured or not configured.strip():
        raise HTTPException(status_code=503, detail="客服工单接口未配置 AGENT_TICKET_KEY")
    if not x_agent_key or not hmac.compare_digest(
        x_agent_key.encode("utf-8"), configured.strip().encode("utf-8")
    ):
        raise HTTPException(status_code=401, detail="客服密钥无效")


@router.get(
    "",
    response_model=list[AgentTicketRead],
    dependencies=[Depends(verify_agent_key)],
)
async def list_agent_tickets(
    status: AgentTicketStatus | None = Query(default=None),
    service: HumanTicketService = Depends(get_agent_ticket_service),
) -> list[AgentTicketRead]:
    return await service.list_all_tickets(status)


@router.get(
    "/page",
    response_model=PageResult[AgentTicketRead],
    dependencies=[Depends(verify_agent_key)],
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
    dependencies=[Depends(verify_agent_key)],
)
async def update_agent_ticket(
    ticket_id: UUID,
    payload: AgentTicketUpdate,
    service: HumanTicketService = Depends(get_agent_ticket_service),
) -> AgentTicketRead:
    return await service.update_ticket(ticket_id, payload)
