from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
import hmac
from typing import Annotated

from fastapi import Depends, Header, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.infra.database import AsyncSessionFactory
from app.modules.audit.schemas import AgentOperator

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


async def verify_agent_operator(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)],
    x_agent_key: Annotated[str | None, Header(alias="X-Agent-Key")] = None,
    x_agent_operator: Annotated[str | None, Header(alias="X-Agent-Operator")] = None,
    session_factory: SessionFactory = Depends(get_auth_session_factory),
) -> AgentOperator:
    """校验工作台访问权限：优先支持 RBAC 角色 Bearer JWT，向后兼容 X-Agent-Key。"""
    if (
        not (x_agent_key or "").strip()
        and credentials is not None
        and credentials.scheme.lower() == "bearer"
        and credentials.credentials
    ):
        async with session_factory() as session:
            user = await AuthService(session).authenticate_token(
                credentials.credentials
            )
        if user.role not in ("agent", "admin"):
            raise HTTPException(status_code=403, detail="当前账号无权访问客服与理赔工作台")
        return AgentOperator(
            operator_type="user_role",
            operator_id=user.id,
            operator_name=(user.display_name or user.username)[:120],
        )

    configured = settings.agent.ticket_key
    if not configured or not configured.strip():
        raise HTTPException(status_code=503, detail="客服工单接口未配置 AGENT_TICKET_KEY")
    if not x_agent_key or not hmac.compare_digest(
        x_agent_key.encode("utf-8"), configured.strip().encode("utf-8")
    ):
        raise HTTPException(status_code=401, detail="客服密钥无效")

    operator_name = (x_agent_operator or "").strip()[:120] or "shared_agent_key"
    return AgentOperator(
        operator_type="agent_key",
        operator_id=None,
        operator_name=operator_name,
    )
