"""Bearer-protected HTTP surface for human support operators."""

import secrets
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.infra.database import get_session

from .operator_schemas import (
    OperatorHandoffTicketRead,
    OperatorTicketEventCreate,
    OperatorTicketStatus,
    OperatorTicketStatusUpdate,
)
from .operator_service import OperatorHumanTicketService


router = APIRouter(
    prefix="/api/v1/operator/human-tickets",
    tags=["客服工单工作台"],
)


async def require_operator_token(
    authorization: Annotated[str | None, Header()] = None,
) -> None:
    configured = settings.operator.api_token
    if configured is None or not configured.get_secret_value():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="客服工作台尚未配置访问令牌",
        )
    scheme, separator, supplied = (authorization or "").partition(" ")
    if (
        not separator
        or scheme.lower() != "bearer"
        or not supplied
        or not secrets.compare_digest(supplied, configured.get_secret_value())
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="客服工作台令牌无效",
            headers={"WWW-Authenticate": "Bearer"},
        )


def get_operator_ticket_service(
    session: AsyncSession = Depends(get_session),
) -> OperatorHumanTicketService:
    return OperatorHumanTicketService(session)


@router.get(
    "",
    response_model=list[OperatorHandoffTicketRead],
    dependencies=[Depends(require_operator_token)],
)
async def list_operator_tickets(
    ticket_status: Annotated[OperatorTicketStatus | None, Query(alias="status")] = None,
    service: OperatorHumanTicketService = Depends(get_operator_ticket_service),
) -> list[OperatorHandoffTicketRead]:
    """List full contact details for operators, optionally filtered by status."""
    return await service.list_tickets(ticket_status)


@router.patch(
    "/{ticket_id}",
    response_model=OperatorHandoffTicketRead,
    dependencies=[Depends(require_operator_token)],
)
async def update_operator_ticket(
    ticket_id: UUID,
    request: OperatorTicketStatusUpdate,
    service: OperatorHumanTicketService = Depends(get_operator_ticket_service),
) -> OperatorHandoffTicketRead:
    return await service.update_status(ticket_id, request.status)


@router.post(
    "/{ticket_id}/events",
    response_model=OperatorHandoffTicketRead,
    dependencies=[Depends(require_operator_token)],
)
async def record_operator_ticket_event(
    ticket_id: UUID,
    request: OperatorTicketEventCreate,
    service: OperatorHumanTicketService = Depends(get_operator_ticket_service),
) -> OperatorHandoffTicketRead:
    """Record a contact outcome and update ticket progress atomically."""
    return await service.record_event(ticket_id, request)
