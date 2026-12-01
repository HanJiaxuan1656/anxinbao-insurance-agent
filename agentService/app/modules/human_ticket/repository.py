from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import HumanHandoffTicket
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

    async def find_owned(
        self, user_id: int, ticket_id: UUID
    ) -> HumanHandoffTicket | None:
        return await self.session.scalar(
            select(HumanHandoffTicket).where(
                HumanHandoffTicket.id == ticket_id,
                HumanHandoffTicket.user_id == user_id,
            )
        )
