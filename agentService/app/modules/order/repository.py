from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import Order


class OrderRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_by_user(self, user_id: int) -> list[Order]:
        result = await self.session.scalars(
            select(Order)
            .where(Order.user_id == user_id)
            .order_by(Order.created_at.desc(), Order.id.desc())
        )
        return list(result.all())

    async def find_owned(self, user_id: int, order_id: UUID) -> Order | None:
        return await self.session.scalar(
            select(Order).where(Order.id == order_id, Order.user_id == user_id)
        )

    async def find_by_idempotency_key(self, idempotency_key: str) -> Order | None:
        return await self.session.scalar(
            select(Order).where(Order.idempotency_key == idempotency_key)
        )
