from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.rate_limit import client_ip_from_request, enforce_rate_limit
from app.infra.database import get_session

from app.usecases.factories import build_auth_service

from .dependencies import get_current_user
from .models import User
from .schemas import AuthTokenResponse, LoginRequest, RegisterRequest, UserRead
from .service import AuthService

router = APIRouter(prefix="/api/v1/auth", tags=["认证接口"])


def get_auth_service(
    session: AsyncSession = Depends(get_session),
) -> AuthService:
    return build_auth_service(session)


@router.post("/register", response_model=AuthTokenResponse)
async def register(
    http_request: Request,
    request: RegisterRequest,
    service: AuthService = Depends(get_auth_service),
) -> AuthTokenResponse:
    """注册新用户并返回访问令牌。"""
    client_ip = client_ip_from_request(http_request)
    await enforce_rate_limit(
        http_request,
        f"auth:register:{client_ip}",
        limit=settings.rate_limit.register_per_minute,
        detail="注册请求过于频繁，请稍后再试",
    )
    return await service.register(request)


@router.post("/login", response_model=AuthTokenResponse)
async def login(
    http_request: Request,
    request: LoginRequest,
    service: AuthService = Depends(get_auth_service),
) -> AuthTokenResponse:
    """使用用户名或邮箱登录并返回访问令牌。"""
    client_ip = client_ip_from_request(http_request)
    await enforce_rate_limit(
        http_request,
        f"auth:login:{client_ip}:{request.account.strip().lower()}",
        limit=settings.rate_limit.login_per_minute,
        detail="登录尝试过于频繁，请稍后再试",
    )
    return await service.login(request)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    current_user: Annotated[User, Depends(get_current_user)],
    service: AuthService = Depends(get_auth_service),
) -> Response:
    """主动退出登录并立即吊销当前账号已签发的所有令牌。"""
    await service.logout(current_user.id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/me", response_model=UserRead)
async def get_me(
    current_user: Annotated[User, Depends(get_current_user)],
) -> UserRead:
    """获取当前已登录用户信息。"""
    return UserRead.model_validate(current_user)
