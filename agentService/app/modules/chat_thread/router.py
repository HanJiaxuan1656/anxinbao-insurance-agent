from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.schemas import PageResult, Pagination
from app.infra.database import get_session
from app.modules.auth.dependencies import get_current_user_id
from app.usecases.factories import build_chat_thread_service

from .schemas import ChatHistoryResponse, ChatThreadCreate, ChatThreadResponse
from .service import ChatThreadService

router = APIRouter(prefix="/api/v1/chat-threads", tags=["会话管理的接口"])


def get_service(request: Request, session: AsyncSession = Depends(get_session)):
    """会话管理服务不绑定模型可用性，避免 AI 熔断或离线影响会话读写与历史查看。"""
    agent = getattr(request.app.state, "agent", None)
    checkpointer = getattr(request.app.state, "checkpointer", None) or getattr(
        agent, "checkpointer", None
    )
    return build_chat_thread_service(
        session,
        agent=agent,
        checkpointer=checkpointer,
    )


@router.post("", response_model=ChatThreadResponse)
async def create_chat_thread(
        request: ChatThreadCreate,
        user_id: Annotated[int, Depends(get_current_user_id)],
        service: ChatThreadService = Depends(get_service),
):
    """创建会话"""

    return await service.add(user_id, request.title)

@router.get("", response_model=list[ChatThreadResponse])
async def list_chat_threads(
    user_id: Annotated[int, Depends(get_current_user_id)],
    service: ChatThreadService = Depends(get_service),
):
    """查询当前用户的会话列表"""

    return await service.list_by_user(user_id)


@router.get("/page", response_model=PageResult[ChatThreadResponse])
async def list_chat_threads_paged(
    user_id: Annotated[int, Depends(get_current_user_id)],
    pagination: Pagination,
    service: ChatThreadService = Depends(get_service),
):
    """分页查询当前用户的会话列表"""
    return await service.list_by_user_paged(user_id, pagination)


@router.patch("/{thread_id}", response_model=ChatThreadResponse)
async def rename(
    thread_id: UUID,
    request: ChatThreadCreate,
    user_id: Annotated[int, Depends(get_current_user_id)],
    service: ChatThreadService = Depends(get_service),
):
    """重命名会话"""

    return await service.rename(thread_id, user_id, request.title)


@router.delete(
    "/{thread_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_chat_thread(
    thread_id: UUID,
    user_id: Annotated[int, Depends(get_current_user_id)],
    service: ChatThreadService = Depends(get_service),
) -> Response:
    """删除指定会话"""

    await service.delete(thread_id, user_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)

@router.get("/{thread_id}/messages", response_model=ChatHistoryResponse)
async def get_chat_history(
    thread_id: UUID,
    user_id: Annotated[int, Depends(get_current_user_id)],
    service: ChatThreadService = Depends(get_service),
):
    """查询指定会话的历史消息"""

    return await service.get_history(thread_id, user_id)
