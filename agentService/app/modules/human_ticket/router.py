from contextlib import aclosing
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from sqlalchemy.ext.asyncio import AsyncSession

from app.infra.database import get_session
from app.modules.chat.router import get_chat_service
from app.modules.chat.schemas import ChatRequest
from app.modules.chat.service import ChatService

from .schemas import HandoffTicketApproval, HandoffTicketRead
from .service import HumanTicketService


class PrivateValidationRoute(APIRoute):
    """Keep raw request values out of this module's validation responses."""

    def get_route_handler(self):
        handler = super().get_route_handler()

        async def validated_handler(request: Request):
            try:
                return await handler(request)
            except RequestValidationError as error:
                return JSONResponse(status_code=422, content={"detail": [
                    {"type": item["type"], "loc": item["loc"], "msg": item["msg"]}
                    for item in error.errors()
                ]})

        return validated_handler


router = APIRouter(
    prefix="/api/v1/human-tickets", tags=["人工服务工单"],
    route_class=PrivateValidationRoute,
)


def get_human_ticket_service(
    session: AsyncSession = Depends(get_session),
) -> HumanTicketService:
    return HumanTicketService(session)


@router.post("", response_model=HandoffTicketRead)
async def create_human_ticket(
    request: HandoffTicketApproval,
    user_id: Annotated[int, Header(alias="x-user-id")],
    chat_service: ChatService = Depends(get_chat_service),
    service: HumanTicketService = Depends(get_human_ticket_service),
) -> HandoffTicketRead:
    """Approve the current handoff draft through the same guarded chat path."""
    events = await chat_service.prepare_chat(user_id, ChatRequest(
        thread_id=request.thread_id, decision=request.decision.model_dump(),
    ))
    ticket_event = None
    async with aclosing(events):
        async for event in events:
            if event.event == "error":
                code = event.data.get("code") if isinstance(event.data, dict) else None
                status_code = 409 if code in {
                    "STALE_HANDOFF_DECISION", "HUMAN_TICKET_CONFLICT",
                } else 502
                raise HTTPException(status_code=status_code, detail={
                    "code": code or "HANDOFF_SUBMISSION_FAILED",
                    "message": "人工服务工单提交未完成，请查询当前状态后重试",
                })
            if event.event == "additional_info" and isinstance(event.data, dict):
                ticket_event = event.data.get("handoff_ticket", ticket_event)
    if not isinstance(ticket_event, dict):
        raise HTTPException(status_code=409, detail="本次确认未生成工单，请查看当前草稿状态")
    ticket = await service.get_ticket_for_draft(
        user_id, request.thread_id, UUID(request.decision.draft_id),
    )
    if ticket is None or str(ticket.id) != str(ticket_event.get("id")):
        raise HTTPException(status_code=409, detail="未找到本次确认的工单，请查看当前草稿状态")
    return ticket


@router.get("", response_model=list[HandoffTicketRead])
async def list_human_tickets(
    user_id: Annotated[int, Header(alias="x-user-id")],
    service: HumanTicketService = Depends(get_human_ticket_service),
) -> list[HandoffTicketRead]:
    return await service.list_tickets(user_id)


@router.get("/{ticket_id}", response_model=HandoffTicketRead)
async def get_human_ticket(
    ticket_id: UUID,
    user_id: Annotated[int, Header(alias="x-user-id")],
    service: HumanTicketService = Depends(get_human_ticket_service),
) -> HandoffTicketRead:
    return await service.get_ticket(user_id=user_id, ticket_id=ticket_id)
