from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import func, select, update

from app.common.pagination import LEGACY_LIST_LIMIT, paginate_scalars
from app.common.schemas import PaginationParams

from .models import ChatThread
from uuid import UUID

class ChatThreadRepository:

    def __init__(self, session:AsyncSession):
        self.session = session

    async def add(self, chat_thread: ChatThread):
        self.session.add(chat_thread)

    async def list_by_user(self, user_id: int) -> list[ChatThread]:
        result = await self.session.scalars(
            select(ChatThread)
            .where(ChatThread.user_id == user_id)
            .order_by(
                ChatThread.updated_at.desc(),
                ChatThread.created_at.desc(),
            )
            .limit(LEGACY_LIST_LIMIT)
        )
        return list(result.all())

    async def list_by_user_paged(
        self, user_id: int, pagination: PaginationParams
    ) -> tuple[list[ChatThread], int]:
        statement = (
            select(ChatThread)
            .where(ChatThread.user_id == user_id)
            .order_by(
                ChatThread.updated_at.desc(),
                ChatThread.created_at.desc(),
            )
        )
        return await paginate_scalars(self.session, statement, pagination)


    async def find_owned(
            self,
            thread_id: UUID,
            user_id: int,
    ) -> ChatThread | None:
        return await self.session.scalar(
            select(ChatThread).where(
                ChatThread.id == thread_id,
                ChatThread.user_id == user_id,
            )
        )

    async def delete(self, thread: ChatThread) -> None:
        await self.session.delete(thread)

    async def touch(self, thread_id: UUID, user_id: int) -> None:
        await self.session.execute(
            update(ChatThread)
            .where(ChatThread.id == thread_id, ChatThread.user_id == user_id)
            .values(updated_at=func.now())
        )
