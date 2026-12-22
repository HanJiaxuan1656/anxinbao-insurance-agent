from collections.abc import Iterable

from jwt import InvalidTokenError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.infra.database import db_transaction

from .exceptions import (
    AuthenticationError,
    InactiveUserError,
    InvalidCredentialsError,
    UserAlreadyExistsError,
)
from .models import User
from .repository import UserRepository
from .schemas import AuthTokenResponse, LoginRequest, RegisterRequest, UserRead
from .security import (
    create_access_token,
    decode_access_token_claims,
    hash_password,
    verify_password,
)


class AuthService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repository = UserRepository(session)

    async def register(self, data: RegisterRequest) -> AuthTokenResponse:
        try:
            async with db_transaction(self.session):
                await self.repository.lock_registration()
                if await self.repository.exists_username_or_email(data.username, data.email):
                    raise UserAlreadyExistsError

                user = User(
                    username=data.username,
                    email=data.email,
                    password_hash=hash_password(data.password),
                    display_name=data.display_name or data.username,
                    status="active",
                )
                await self.repository.create(user)
        except IntegrityError as exc:
            raise UserAlreadyExistsError from exc

        return self._build_token_response(user)

    async def login(self, data: LoginRequest) -> AuthTokenResponse:
        user = await self.repository.find_by_account(data.account, data.login_type)
        if user is None or not verify_password(data.password, user.password_hash):
            raise InvalidCredentialsError
        if user.status != "active":
            raise InactiveUserError
        return self._build_token_response(user)

    async def authenticate_token(self, token: str) -> User:
        try:
            user_id, token_version = decode_access_token_claims(token)
        except InvalidTokenError as exc:
            raise AuthenticationError from exc

        user = await self.repository.find_by_id(user_id)
        if (
            user is None
            or user.status != "active"
            or int(getattr(user, "token_version", 1)) != token_version
        ):
            raise AuthenticationError
        return user

    async def logout(self, user_id: int) -> None:
        """递增服务端令牌版本号，立即吊销该用户此前签发的所有访问令牌。"""
        async with db_transaction(self.session):
            await self.repository.increment_token_version(user_id)

    async def find_users_by_ids(self, user_ids: Iterable[int]) -> dict[int, User]:
        """按 ID 集合批量读取用户基础资料，供跨领域只读视图装配使用。"""
        return await self.repository.find_by_ids(user_ids)

    @staticmethod
    def _build_token_response(user: User) -> AuthTokenResponse:
        token, expires_in = create_access_token(
            user.id,
            token_version=int(getattr(user, "token_version", 1)),
        )
        return AuthTokenResponse(
            access_token=token,
            expires_in=expires_in,
            user=UserRead.model_validate(user),
        )
