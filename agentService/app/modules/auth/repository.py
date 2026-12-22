from collections.abc import Iterable

from sqlalchemy import func, or_, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from .models import User
from .exceptions import AmbiguousLoginAccountError
from .schemas import LoginType

# All API workers use the same short transaction lock before checking either
# identifier namespace, including cross-field collisions.
_REGISTRATION_LOCK_ID = 0x484D415554485245


class UserRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def find_by_id(self, user_id: int) -> User | None:
        return await self.session.scalar(
            select(User).where(User.id == user_id)
        )

    async def find_by_ids(self, user_ids: Iterable[int]) -> dict[int, User]:
        ids = {int(uid) for uid in user_ids if uid is not None}
        if not ids:
            return {}
        rows = await self.session.scalars(select(User).where(User.id.in_(ids)))
        return {user.id: user for user in rows}

    async def lock_registration(self) -> None:
        if self.session.get_bind().dialect.name == "postgresql":
            await self.session.execute(
                text("SELECT pg_advisory_xact_lock(:lock_id)"),
                {"lock_id": _REGISTRATION_LOCK_ID},
            )

    async def find_by_account(self, account: str, login_type: LoginType = "auto") -> User | None:
        normalized = account.strip()
        if not normalized:
            return None
        username_match = User.username == normalized
        email_match = func.lower(User.email) == normalized.lower()
        if login_type == "username":
            condition = username_match
        elif login_type == "email":
            condition = email_match
        else:
            condition = or_(username_match, email_match)
        matches = list((await self.session.scalars(
            select(User).where(condition).limit(2)
        )).all())
        if len(matches) > 1:
            raise AmbiguousLoginAccountError
        return matches[0] if matches else None

    async def exists_username_or_email(self, username: str, email: str) -> bool:
        existing = await self.session.scalar(
            select(User.id).where(
                or_(
                    User.username == username,
                    func.lower(User.email) == email.lower(),
                    func.lower(User.username) == email.lower(),
                    func.lower(User.email) == username.lower(),
                )
            )
        )
        return existing is not None

    async def create(self, user: User) -> User:
        self.session.add(user)
        await self.session.flush()
        await self.session.refresh(user)
        return user

    async def increment_token_version(self, user_id: int) -> None:
        await self.session.execute(
            update(User)
            .where(User.id == user_id)
            .values(token_version=User.token_version + 1)
        )
