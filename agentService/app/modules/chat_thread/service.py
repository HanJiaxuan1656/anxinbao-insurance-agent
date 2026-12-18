from sqlalchemy.ext.asyncio import AsyncSession

from app.common.schemas import PageResult, PaginationParams
from app.infra.database import db_transaction
from app.modules.chat_thread.schemas import ChatThreadResponse

from .repository import ChatThreadRepository
from .models import ChatThread
from app.modules.chat_thread.exceptions import ChatThreadNotFoundError
from uuid import UUID

from langgraph.graph.state import CompiledStateGraph
from langchain_core.messages import AIMessage, HumanMessage
from app.agents.stream_adapter import ToolPreambleFilter
from app.infra.checkpointer import (
    delete_thread_atomically,
    resolve_pending_interrupts,
)
from app.infra.thread_coordination import thread_operation
from app.modules.chat_thread.schemas import (
    ChatHistoryResponse,
    ChatMessageResponse,
)

class ChatThreadService:

    def __init__(self, session: AsyncSession, agent: CompiledStateGraph | None = None):
        self.session = session
        self.repository = ChatThreadRepository(session)
        self.agent = agent

    async def ensure_owned(self, thread_id: UUID, user_id: int) -> ChatThread:
        thread = await self.repository.find_owned(thread_id, user_id)
        if thread is None:
            raise ChatThreadNotFoundError
        return thread

    async def touch(self, thread_id: UUID, user_id: int) -> None:
        async with db_transaction(self.session):
            await self.repository.touch(thread_id, user_id)

    async def add(self, user_id: int, title: str):
        async with db_transaction(self.session):
            chat_thread = ChatThread(user_id=user_id, title=title)
            await self.repository.add(chat_thread)
            return chat_thread

    async def list_by_user(self, user_id: int) -> list[ChatThread]:
        return await self.repository.list_by_user(user_id)

    async def list_by_user_paged(
        self, user_id: int, pagination: PaginationParams
    ) -> PageResult[ChatThreadResponse]:
        threads, total = await self.repository.list_by_user_paged(user_id, pagination)
        return PageResult(
            items=[ChatThreadResponse.model_validate(t) for t in threads],
            page=pagination.page,
            page_size=pagination.page_size,
            total=total,
        )


    async def rename(
            self,
            thread_id: UUID,
            user_id: int,
            title: str
    ) -> ChatThread:
        async with thread_operation(thread_id):
            async with db_transaction(self.session):
                thread = await self.repository.find_owned(thread_id, user_id)
                if thread is None:
                    raise ChatThreadNotFoundError
                thread.title = title
                await self.session.flush()
                await self.session.refresh(thread)

        return thread

    async def delete(
            self,
            thread_id: UUID,
            user_id: int,
    ) -> None:
        async with thread_operation(thread_id):
            deleted = await delete_thread_atomically(
                thread_id, user_id, self.agent.checkpointer
            )
            if not deleted:
                raise ChatThreadNotFoundError

    async def get_history(
            self,
            thread_id: UUID,
            user_id: int,
    ) -> ChatHistoryResponse:
        # 1.校验会话归属
        thread = await self.repository.find_owned(thread_id, user_id)
        if thread is None:
            raise ChatThreadNotFoundError

        # 2.读取Agent最新状态与挂起中断（兼容中断后写入 additional_info 产生的 update 检查点）
        config = {"configurable": {"thread_id": str(thread_id)}}
        snapshot, interrupts = await resolve_pending_interrupts(self.agent, config)
        additional_infos = snapshot.values.get("additional_info", {}) or {}

        # 3.只保留用户消息和可展示的 AI 回复：过滤内部指令与工具前置过渡语，
        # 并把同一轮内经前置过滤器放行的分段正文字段与引用合并还原，确保与流式输出严格一致。
        messages: list[ChatMessageResponse] = []
        for message in snapshot.values.get("messages", []):
            if isinstance(message, (HumanMessage, AIMessage)) and message.additional_kwargs.get("internal_instruction"):
                continue
            if isinstance(message, HumanMessage):
                if message.text:
                    messages.append(ChatMessageResponse(role="user", content=message.text))
                continue
            if not isinstance(message, AIMessage):
                continue
            if message.tool_calls and ToolPreambleFilter.is_suppressed_tool_text(message.text):
                continue
            if not message.text:
                continue

            msg_info = additional_infos.get(message.id)
            if messages and messages[-1].role == "assistant":
                prev = messages[-1]
                merged_info = (
                    {**(prev.additional_info or {}), **(msg_info or {})}
                    if (prev.additional_info or msg_info)
                    else None
                )
                messages[-1] = ChatMessageResponse(
                    role="assistant",
                    content=f"{prev.content}\n\n{message.text}",
                    additional_info=merged_info,
                )
            else:
                messages.append(
                    ChatMessageResponse(
                        role="assistant",
                        content=message.text,
                        additional_info=msg_info,
                    )
                )

        # 4.未处理的 interrupt 也要返回，防止刷新后确认卡片丢失
        return ChatHistoryResponse(
            thread_id=thread_id,
            messages=messages,
            interrupt=interrupts[0].value if interrupts else None,
        )

