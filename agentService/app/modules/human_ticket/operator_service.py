"""Operator-only query and lifecycle operations for callback tickets."""

from uuid import UUID

from app.core.exceptions import ApplicationError

from .operator_schemas import (
    OperatorHandoffTicketRead,
    OperatorTicketEventCreate,
    OperatorTicketStatus,
)
from .repository import HumanTicketRepository


class InvalidOperatorTicketTransitionError(ApplicationError):
    status_code = 409
    code = "INVALID_HUMAN_TICKET_TRANSITION"
    message = "该工单当前状态不能执行此操作"


class OperatorHumanTicketNotFoundError(ApplicationError):
    status_code = 404
    code = "HUMAN_TICKET_NOT_FOUND"
    message = "人工服务工单不存在"


_EVENT_STATUS: dict[str, str] = {
    "contact_no_answer": "in_progress",
    "follow_up_needed": "in_progress",
    "user_withdrew": "withdrawn",
    "issue_resolved": "resolved",
    "representative_requested": "pending_representative",
}
_TERMINAL_STATUSES = {"closed", "withdrawn"}


class OperatorHumanTicketService:
    def __init__(self, session):
        self.session = session
        self.repository = HumanTicketRepository(session)

    async def list_tickets(
        self, status: OperatorTicketStatus | None = None
    ) -> list[OperatorHandoffTicketRead]:
        tickets = await self.repository.list_for_operator(status)
        events = await self.repository.list_events_for_tickets([ticket.id for ticket in tickets])
        events_by_ticket: dict[UUID, list] = {}
        for event in events:
            events_by_ticket.setdefault(event.ticket_id, []).append(event)
        return [
            self._read_ticket(ticket, events_by_ticket.get(ticket.id, []))
            for ticket in tickets
        ]

    @staticmethod
    def _read_ticket(ticket, events=None) -> OperatorHandoffTicketRead:
        return OperatorHandoffTicketRead.model_validate(ticket).model_copy(
            update={"events": events or []}
        )

    async def update_status(
        self, ticket_id: UUID, status: OperatorTicketStatus
    ) -> OperatorHandoffTicketRead:
        ticket = await self.repository.find_by_ticket_id(ticket_id)
        if ticket is None:
            raise OperatorHumanTicketNotFoundError
        if status == ticket.status:
            events = await self.repository.list_events_for_tickets([ticket.id])
            return self._read_ticket(ticket, events)
        if status != "in_progress" or ticket.status not in {
            "open", "in_progress", "resolved", "pending_representative"
        }:
            raise InvalidOperatorTicketTransitionError
        ticket.status = status
        await self.session.commit()
        await self.session.refresh(ticket)
        events = await self.repository.list_events_for_tickets([ticket.id])
        return self._read_ticket(ticket, events)

    async def record_event(
        self, ticket_id: UUID, data: OperatorTicketEventCreate
    ) -> OperatorHandoffTicketRead:
        ticket = await self.repository.find_by_ticket_id(ticket_id)
        if ticket is None:
            raise OperatorHumanTicketNotFoundError
        if ticket.status in _TERMINAL_STATUSES:
            raise InvalidOperatorTicketTransitionError

        ticket.status = _EVENT_STATUS[data.outcome]
        await self.repository.create_operator_event(ticket_id, data)
        await self.session.commit()
        await self.session.refresh(ticket)
        events = await self.repository.list_events_for_tickets([ticket.id])
        return self._read_ticket(ticket, events)
