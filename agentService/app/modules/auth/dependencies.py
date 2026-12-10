from collections.abc import AsyncIterator, Callable
from contextlib import AbstractAsyncContextManager
from typing import Annotated

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.infra.database import AsyncSessionFactory

from .exceptions import AuthenticationError
from .models import User
from .service import AuthService

_bearer_scheme = HTTPBearer(auto_error=False)
SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


def get_auth_session_factory() -> SessionFactory:
    """为鉴权提供独立的短生命期会话工厂。

    认证只做一次只读查询，不能复用业务路由的 Depends(get_session)，否则：
    1) 查询用户会隐式开启事务，导致后续 service.session.begin() 报冲突；
    2) 长耗时 SSE 请求（/api/v1/chat）会全程占用一条业务数据库连接。
    """
    return AsyncSessionFactory


async def get_current_user(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)],
    session_factory: SessionFactory = Depends(get_auth_session_factory),
) -> User:
    """校验 Bearer JWT 并返回当前有效用户；未携带或无效统一抛 401。"""
    if (
        credentials is None
        or credentials.scheme.lower() != "bearer"
        or not credentials.credentials
    ):
        raise AuthenticationError
    async with session_factory() as session:
        return await AuthService(session).authenticate_token(credentials.credentials)


async def get_current_user_id(
    current_user: Annotated[User, Depends(get_current_user)],
) -> int:
    """为受保护业务接口提供经服务端验证的 user_id。"""
    return current_user.id
