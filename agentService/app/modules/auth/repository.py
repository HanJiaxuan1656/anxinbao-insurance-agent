from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import User


class UserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def find_by_id(self, user_id: int) -> User | None:
        return await self.session.scalar(
            select(User).where(User.id == user_id)
        )

    async def find_by_account(self, account: str) -> User | None:
        normalized = account.strip()
        if not normalized:
            return None
        return await self.session.scalar(
            select(User).where(
                or_(
                    User.username == normalized,
                    func.lower(User.email) == normalized.lower(),
                )
            )
        )

    async def exists_username_or_email(self, username: str, email: str) -> bool:
        existing = await self.session.scalar(
            select(User.id).where(
                or_(
                    User.username == username,
                    func.lower(User.email) == email.lower(),
                )
            )
        )
        return existing is not None

    async def create(self, user: User) -> User:
        self.session.add(user)
        await self.session.flush()
        await self.session.refresh(user)
        return user
