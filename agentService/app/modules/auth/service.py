from jwt import InvalidTokenError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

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
    decode_access_token,
    hash_password,
    verify_password,
)


class AuthService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repository = UserRepository(session)

    async def register(self, data: RegisterRequest) -> AuthTokenResponse:
        try:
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
            await self.session.commit()
        except IntegrityError as exc:
            await self.session.rollback()
            raise UserAlreadyExistsError from exc
        except BaseException:
            await self.session.rollback()
            raise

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
            user_id = decode_access_token(token)
        except InvalidTokenError as exc:
            raise AuthenticationError from exc

        user = await self.repository.find_by_id(user_id)
        if user is None or user.status != "active":
            raise AuthenticationError
        return user

    @staticmethod
    def _build_token_response(user: User) -> AuthTokenResponse:
        token, expires_in = create_access_token(user.id)
        return AuthTokenResponse(
            access_token=token,
            expires_in=expires_in,
            user=UserRead.model_validate(user),
        )
