from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ApplicationError

from .repository import HumanTicketRepository
from .schemas import HandoffTicketCreate, HandoffTicketRead


class HumanTicketNotFoundError(ApplicationError):
    status_code = 404
    code = "HUMAN_TICKET_NOT_FOUND"
    message = "人工服务工单不存在或不属于当前用户"


class HumanTicketConflictError(ApplicationError):
    status_code = 409
    code = "HUMAN_TICKET_CONFLICT"
    message = "该会话草稿已绑定其他用户的人工服务工单"


class HumanTicketService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.repository = HumanTicketRepository(session)

    async def create_or_get_ticket(
        self,
        user_id: int,
        thread_id: UUID,
        draft_id: UUID,
        data: HandoffTicketCreate,
    ) -> HandoffTicketRead:
        existing = await self.repository.find_by_idempotency(thread_id, draft_id)
        if existing is not None:
            if existing.user_id != user_id:
                raise HumanTicketConflictError
            return HandoffTicketRead.from_ticket(existing)

        try:
            ticket = await self.repository.create(
                user_id=user_id,
                thread_id=thread_id,
                draft_id=draft_id,
                data=data,
            )
            await self.session.commit()
        except IntegrityError:
            # Another approval may have won the unique (thread_id, draft_id)
            # race. Re-read the winner and preserve idempotent behavior.
            await self.session.rollback()
            existing = await self.repository.find_by_idempotency(thread_id, draft_id)
            if existing is None:
                raise
            if existing.user_id != user_id:
                raise HumanTicketConflictError
            ticket = existing
        except BaseException:
            await self.session.rollback()
            raise
        return HandoffTicketRead.from_ticket(ticket)

    async def list_tickets(self, user_id: int) -> list[HandoffTicketRead]:
        tickets = await self.repository.list_by_user(user_id)
        return [HandoffTicketRead.from_ticket(ticket) for ticket in tickets]

    async def get_ticket_for_draft(
        self, user_id: int, thread_id: UUID, draft_id: UUID
    ) -> HandoffTicketRead | None:
        ticket = await self.repository.find_by_idempotency(thread_id, draft_id)
        if ticket is None or ticket.user_id != user_id:
            return None
        return HandoffTicketRead.from_ticket(ticket)

    async def get_ticket(self, user_id: int, ticket_id: UUID) -> HandoffTicketRead:
        ticket = await self.repository.find_owned(user_id, ticket_id)
        if ticket is None:
            raise HumanTicketNotFoundError
        return HandoffTicketRead.from_ticket(ticket)
