from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import HumanHandoffTicket, HumanHandoffTicketEvent
from .operator_schemas import OperatorTicketEventCreate
from .schemas import HandoffTicketCreate


class HumanTicketRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def find_by_idempotency(
        self, thread_id: UUID, draft_id: UUID
    ) -> HumanHandoffTicket | None:
        return await self.session.scalar(
            select(HumanHandoffTicket).where(
                HumanHandoffTicket.thread_id == thread_id,
                HumanHandoffTicket.draft_id == draft_id,
            )
        )

    async def create(
        self,
        user_id: int,
        thread_id: UUID,
        draft_id: UUID,
        data: HandoffTicketCreate,
    ) -> HumanHandoffTicket:
        ticket = HumanHandoffTicket(
            user_id=user_id,
            thread_id=thread_id,
            draft_id=draft_id,
            category=data.category,
            reason=data.reason,
            contact_name=data.contact_name,
            contact_phone=data.contact_phone,
            policy_no=data.policy_no,
            preferred_time=data.preferred_time,
        )
        self.session.add(ticket)
        await self.session.flush()
        return ticket

    async def list_by_user(self, user_id: int) -> list[HumanHandoffTicket]:
        result = await self.session.scalars(
            select(HumanHandoffTicket)
            .where(HumanHandoffTicket.user_id == user_id)
            .order_by(
                HumanHandoffTicket.created_at.desc(),
                HumanHandoffTicket.id.desc(),
            )
        )
        return list(result.all())

    async def list_for_operator(
        self, status: str | None = None
    ) -> list[HumanHandoffTicket]:
        statement = select(HumanHandoffTicket)
        if status is not None:
            statement = statement.where(HumanHandoffTicket.status == status)
        result = await self.session.scalars(
            statement.order_by(
                HumanHandoffTicket.created_at.asc(),
                HumanHandoffTicket.id.asc(),
            )
        )
        return list(result.all())

    async def find_by_ticket_id(
        self, ticket_id: UUID
    ) -> HumanHandoffTicket | None:
        return await self.session.scalar(
            select(HumanHandoffTicket).where(HumanHandoffTicket.id == ticket_id)
        )

    async def list_events_for_tickets(
        self, ticket_ids: list[UUID]
    ) -> list[HumanHandoffTicketEvent]:
        if not ticket_ids:
            return []
        result = await self.session.scalars(
            select(HumanHandoffTicketEvent)
            .where(HumanHandoffTicketEvent.ticket_id.in_(ticket_ids))
            .order_by(
                HumanHandoffTicketEvent.created_at.asc(),
                HumanHandoffTicketEvent.id.asc(),
            )
        )
        return list(result.all())

    async def create_operator_event(
        self, ticket_id: UUID, data: OperatorTicketEventCreate
    ) -> HumanHandoffTicketEvent:
        event = HumanHandoffTicketEvent(
            ticket_id=ticket_id,
            outcome=data.outcome,
            note=data.note,
            follow_up_at=data.follow_up_at,
        )
        self.session.add(event)
        await self.session.flush()
        return event

    async def find_owned(
        self, user_id: int, ticket_id: UUID
    ) -> HumanHandoffTicket | None:
        return await self.session.scalar(
            select(HumanHandoffTicket).where(
                HumanHandoffTicket.id == ticket_id,
                HumanHandoffTicket.user_id == user_id,
            )
        )
