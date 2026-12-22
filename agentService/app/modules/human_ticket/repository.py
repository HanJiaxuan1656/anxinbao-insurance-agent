from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.pagination import LEGACY_LIST_LIMIT, paginate_scalars
from app.common.schemas import PaginationParams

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
        await self.session.refresh(ticket)
        return ticket

    async def list_by_user(self, user_id: int) -> list[HumanHandoffTicket]:
        result = await self.session.scalars(
            select(HumanHandoffTicket)
            .where(HumanHandoffTicket.user_id == user_id)
            .order_by(
                HumanHandoffTicket.created_at.desc(),
                HumanHandoffTicket.id.desc(),
            )
            .limit(LEGACY_LIST_LIMIT)
        )
        return list(result.all())

    async def list_by_user_paged(
        self, user_id: int, pagination: PaginationParams
    ) -> tuple[list[HumanHandoffTicket], int]:
        statement = (
            select(HumanHandoffTicket)
            .where(HumanHandoffTicket.user_id == user_id)
            .order_by(
                HumanHandoffTicket.created_at.desc(),
                HumanHandoffTicket.id.desc(),
            )
        )
        return await paginate_scalars(self.session, statement, pagination)

    async def find_owned(
        self, user_id: int, ticket_id: UUID
    ) -> HumanHandoffTicket | None:
        return await self.session.scalar(
            select(HumanHandoffTicket).where(
                HumanHandoffTicket.id == ticket_id,
                HumanHandoffTicket.user_id == user_id,
            )
        )

    async def list_all(
        self, status: str | None = None
    ) -> list[HumanHandoffTicket]:
        """客服侧查询：不带 user_id 过滤，可按状态筛选。"""
        statement = select(HumanHandoffTicket)
        if status is not None:
            statement = statement.where(HumanHandoffTicket.status == status)
        statement = statement.order_by(
            HumanHandoffTicket.created_at.desc(),
            HumanHandoffTicket.id.desc(),
        ).limit(LEGACY_LIST_LIMIT)
        result = await self.session.scalars(statement)
        return list(result.all())

    async def list_all_paged(
        self, pagination: PaginationParams, status: str | None = None
    ) -> tuple[list[HumanHandoffTicket], int]:
        """客服侧分页查询：不带 user_id 过滤，可按状态筛选。"""
        statement = select(HumanHandoffTicket)
        if status is not None:
            statement = statement.where(HumanHandoffTicket.status == status)
        statement = statement.order_by(
            HumanHandoffTicket.created_at.desc(),
            HumanHandoffTicket.id.desc(),
        )
        return await paginate_scalars(self.session, statement, pagination)

    async def lock_for_update(self, ticket_id: UUID) -> HumanHandoffTicket | None:
        return await self.session.scalar(
            select(HumanHandoffTicket).where(
                HumanHandoffTicket.id == ticket_id
            ).with_for_update().execution_options(populate_existing=True)
        )
