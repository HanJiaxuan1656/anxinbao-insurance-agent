from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.schemas import PageResult, Pagination
from app.infra.database import get_session
from app.modules.auth.dependencies import get_current_user_id

from app.usecases.factories import build_human_ticket_service

from .schemas import HandoffTicketCreate, HandoffTicketRead
from .service import HumanTicketService

router = APIRouter(prefix="/api/v1/human-tickets", tags=["人工服务工单"])


def get_human_ticket_service(
    session: AsyncSession = Depends(get_session),
) -> HumanTicketService:
    return build_human_ticket_service(session)


@router.post("", response_model=HandoffTicketRead)
async def create_human_ticket(
    request: HandoffTicketCreate,
    user_id: Annotated[int, Depends(get_current_user_id)],
    thread_id: UUID | None = Query(default=None),
    draft_id: UUID | None = Query(default=None),
    service: HumanTicketService = Depends(get_human_ticket_service),
) -> HandoffTicketRead:
    resolved_thread_id = thread_id or request.thread_id
    resolved_draft_id = draft_id or request.draft_id
    if resolved_thread_id is None or resolved_draft_id is None:
        # Let FastAPI produce a normal validation-shaped 422 without creating
        # a ticket. Explicit query/body support keeps the API backward tolerant.
        from fastapi import HTTPException

        raise HTTPException(
            status_code=422,
            detail="thread_id 和 draft_id 是必填项",
        )
    return await service.create_or_get_ticket(
        user_id=user_id,
        thread_id=resolved_thread_id,
        draft_id=resolved_draft_id,
        data=request,
    )


@router.get("", response_model=list[HandoffTicketRead])
async def list_human_tickets(
    user_id: Annotated[int, Depends(get_current_user_id)],
    service: HumanTicketService = Depends(get_human_ticket_service),
) -> list[HandoffTicketRead]:
    return await service.list_tickets(user_id)


@router.get("/page", response_model=PageResult[HandoffTicketRead])
async def list_human_tickets_paged(
    user_id: Annotated[int, Depends(get_current_user_id)],
    pagination: Pagination,
    service: HumanTicketService = Depends(get_human_ticket_service),
) -> PageResult[HandoffTicketRead]:
    return await service.list_tickets_paged(user_id, pagination)


@router.get("/{ticket_id}", response_model=HandoffTicketRead)
async def get_human_ticket(
    ticket_id: UUID,
    user_id: Annotated[int, Depends(get_current_user_id)],
    service: HumanTicketService = Depends(get_human_ticket_service),
) -> HandoffTicketRead:
    return await service.get_ticket(user_id=user_id, ticket_id=ticket_id)
