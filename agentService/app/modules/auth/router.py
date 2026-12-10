from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.infra.database import get_session

from .dependencies import get_current_user
from .models import User
from .schemas import AuthTokenResponse, LoginRequest, RegisterRequest, UserRead
from .service import AuthService

router = APIRouter(prefix="/api/v1/auth", tags=["认证接口"])


def get_auth_service(
    session: AsyncSession = Depends(get_session),
) -> AuthService:
    return AuthService(session)


@router.post("/register", response_model=AuthTokenResponse)
async def register(
    request: RegisterRequest,
    service: AuthService = Depends(get_auth_service),
) -> AuthTokenResponse:
    """注册新用户并返回访问令牌。"""
    return await service.register(request)


@router.post("/login", response_model=AuthTokenResponse)
async def login(
    request: LoginRequest,
    service: AuthService = Depends(get_auth_service),
) -> AuthTokenResponse:
    """使用用户名或邮箱登录并返回访问令牌。"""
    return await service.login(request)


@router.get("/me", response_model=UserRead)
async def get_me(
    current_user: Annotated[User, Depends(get_current_user)],
) -> UserRead:
    """获取当前已登录用户信息。"""
    return UserRead.model_validate(current_user)
