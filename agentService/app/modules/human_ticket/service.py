from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.schemas import PageResult, PaginationParams
from app.core.exceptions import ApplicationError
from app.infra.database import db_transaction
from app.modules.audit.schemas import AgentOperator
from app.modules.audit.service import AgentAuditService

from .agent_schemas import AgentTicketRead, AgentTicketUpdate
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


class AgentTicketNotFoundError(ApplicationError):
    status_code = 404
    code = "AGENT_TICKET_NOT_FOUND"
    message = "人工服务工单不存在"


class TicketUpdateConflictError(ApplicationError):
    status_code = 409
    code = "TICKET_UPDATE_CONFLICT"
    message = "工单已被其他客服更新，请刷新后核对最新处理记录"


class HumanTicketService:
    def __init__(
        self,
        session: AsyncSession,
        *,
        audit_service: AgentAuditService | None = None,
    ):
        self.session = session
        self.repository = HumanTicketRepository(session)
        self.audit_service = audit_service or AgentAuditService(session)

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
            async with db_transaction(self.session):
                ticket = await self.repository.create(
                    user_id=user_id,
                    thread_id=thread_id,
                    draft_id=draft_id,
                    data=data,
                )
        except IntegrityError:
            # Another approval may have won the unique (thread_id, draft_id)
            # race. Re-read the winner and preserve idempotent behavior.
            existing = await self.repository.find_by_idempotency(thread_id, draft_id)
            if existing is None:
                raise
            if existing.user_id != user_id:
                raise HumanTicketConflictError
            ticket = existing
        return HandoffTicketRead.from_ticket(ticket)

    async def list_tickets(self, user_id: int) -> list[HandoffTicketRead]:
        tickets = await self.repository.list_by_user(user_id)
        return [HandoffTicketRead.from_ticket(ticket) for ticket in tickets]

    async def list_tickets_paged(
        self, user_id: int, pagination: PaginationParams
    ) -> PageResult[HandoffTicketRead]:
        tickets, total = await self.repository.list_by_user_paged(user_id, pagination)
        return PageResult(
            items=[HandoffTicketRead.from_ticket(ticket) for ticket in tickets],
            page=pagination.page,
            page_size=pagination.page_size,
            total=total,
        )

    async def get_ticket(self, user_id: int, ticket_id: UUID) -> HandoffTicketRead:
        ticket = await self.repository.find_owned(user_id, ticket_id)
        if ticket is None:
            raise HumanTicketNotFoundError
        return HandoffTicketRead.from_ticket(ticket)

    async def list_all_tickets(
        self, status: str | None = None
    ) -> list[AgentTicketRead]:
        """客服侧全量列表：不带 user_id 过滤，返回未脱敏视图。"""
        tickets = await self.repository.list_all(status)
        return [AgentTicketRead.from_ticket(ticket) for ticket in tickets]

    async def list_all_tickets_paged(
        self, pagination: PaginationParams, status: str | None = None
    ) -> PageResult[AgentTicketRead]:
        """客服侧分页列表：不带 user_id 过滤，返回未脱敏视图。"""
        tickets, total = await self.repository.list_all_paged(pagination, status)
        return PageResult(
            items=[AgentTicketRead.from_ticket(ticket) for ticket in tickets],
            page=pagination.page,
            page_size=pagination.page_size,
            total=total,
        )

    async def update_ticket(
        self,
        ticket_id: UUID,
        data: AgentTicketUpdate,
        *,
        operator: AgentOperator | None = None,
    ) -> AgentTicketRead:
        async with db_transaction(self.session):
            ticket = await self.repository.lock_for_update(ticket_id)
            if ticket is None:
                raise AgentTicketNotFoundError
            if ticket.updated_at != data.expected_updated_at:
                raise TicketUpdateConflictError
            before_state = {
                "status": ticket.status,
                "handler_note": ticket.handler_note,
            }
            previous = ticket.updated_at
            if previous.tzinfo is None:
                previous = previous.replace(tzinfo=timezone.utc)
            ticket.status = data.status
            ticket.handler_note = data.handler_note
            ticket.handled_at = max(datetime.now(timezone.utc), previous + timedelta(microseconds=1))
            ticket.updated_at = ticket.handled_at
            await self.audit_service.record(
                entity_type="human_ticket",
                entity_id=ticket.id,
                action="update_status",
                operator=operator or AgentOperator(),
                before_state=before_state,
                after_state={
                    "status": ticket.status,
                    "handler_note": ticket.handler_note,
                },
                note=data.handler_note,
            )
            await self.session.flush()
            await self.session.refresh(ticket)
        return AgentTicketRead.from_ticket(ticket)
