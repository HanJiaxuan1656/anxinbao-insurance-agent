from typing import Any
from uuid import UUID

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.graph.state import CompiledStateGraph
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.stream_adapter import ToolPreambleFilter
from app.common.schemas import PageResult, PaginationParams
from app.infra.checkpointer import (
    delete_thread_atomically,
    resolve_pending_interrupts,
)
from app.infra.database import db_transaction
from app.infra.thread_coordination import thread_operation
from app.modules.chat_thread.exceptions import ChatThreadNotFoundError
from app.modules.chat_thread.schemas import (
    ChatHistoryResponse,
    ChatMessageResponse,
    ChatThreadResponse,
)

from .models import ChatThread
from .repository import ChatThreadRepository


class ChatThreadService:

    def __init__(
        self,
        session: AsyncSession,
        agent: CompiledStateGraph | None = None,
        checkpointer: Any = None,
    ):
        self.session = session
        self.repository = ChatThreadRepository(session)
        self.agent = agent
        self.checkpointer = checkpointer or getattr(agent, "checkpointer", None)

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
            if self.checkpointer is not None:
                deleted = await delete_thread_atomically(
                    thread_id, user_id, self.checkpointer
                )
                if not deleted:
                    raise ChatThreadNotFoundError
                return

            async with db_transaction(self.session):
                thread = await self.repository.find_owned(thread_id, user_id)
                if thread is None:
                    raise ChatThreadNotFoundError
                await self.repository.delete(thread)

    async def _load_checkpoint_state(
            self,
            config: dict[str, Any],
    ) -> tuple[dict[str, Any], Any | None]:
        if self.agent is not None:
            snapshot, interrupts = await resolve_pending_interrupts(self.agent, config)
            values = getattr(snapshot, "values", None) or {}
            return values, (interrupts[0].value if interrupts else None)

        if self.checkpointer is not None and callable(
            getattr(self.checkpointer, "aget_tuple", None)
        ):
            ckpt = await self.checkpointer.aget_tuple(config)
            if ckpt is None:
                return {}, None
            values = (getattr(ckpt, "checkpoint", None) or {}).get("channel_values", {}) or {}
            interrupt_val = None
            for write in getattr(ckpt, "pending_writes", None) or ():
                if len(write) >= 3 and write[1] == "__interrupt__":
                    payload = write[2]
                    first = payload[0] if isinstance(payload, (list, tuple)) and payload else payload
                    interrupt_val = getattr(first, "value", first)
                    break
            return values, interrupt_val

        return {}, None

    async def get_history(
            self,
            thread_id: UUID,
            user_id: int,
    ) -> ChatHistoryResponse:
        # 1.校验会话归属
        thread = await self.repository.find_owned(thread_id, user_id)
        if thread is None:
            raise ChatThreadNotFoundError

        # 2.读取Agent或Checkpointer最新状态与挂起中断
        config = {"configurable": {"thread_id": str(thread_id)}}
        values, interrupt_value = await self._load_checkpoint_state(config)
        additional_infos = values.get("additional_info", {}) or {}

        # 3.只保留用户消息和可展示的 AI 回复：过滤内部指令与工具前置过渡语，
        # 并把同一轮内经前置过滤器放行的分段正文字段与引用合并还原，确保与流式输出严格一致。
        messages: list[ChatMessageResponse] = []
        for message in values.get("messages", []):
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
            interrupt=interrupt_value,
        )

