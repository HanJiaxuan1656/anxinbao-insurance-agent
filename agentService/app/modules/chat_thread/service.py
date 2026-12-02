from sqlalchemy.ext.asyncio import AsyncSession

from .repository import ChatThreadRepository
from .models import ChatThread
from uuid import UUID
from app.modules.chat_thread.exceptions import ChatThreadNotFoundError
from app.modules.chat.service import is_internal_message
from langgraph.graph.state import CompiledStateGraph
from uuid import UUID
from langchain_core.messages import AIMessage, HumanMessage
from app.infra.checkpointer import delete_thread_atomically
from app.infra.thread_coordination import thread_operation
from app.modules.chat_thread.schemas import (
    ChatHistoryResponse,
    ChatMessageResponse,
)

class ChatThreadService:

    def __init__(self, session: AsyncSession,agent: CompiledStateGraph):
        self.session = session
        self.repository = ChatThreadRepository(session)
        self.agent = agent

    async def add(self, user_id: int , title: str):
        # 用上下文管理，开启事务，运行完成，自动commit，出现异常，自动rollback
        async with self.session.begin():
            # 创建对象，对象 映射 到数据库 一条数据
            chat_thread = ChatThread(user_id = user_id, title = title)
            # 新增对象，就是插入一条数据
            await self.repository.add(chat_thread)

            return chat_thread

    async def list_by_user(self, user_id: int) -> list[ChatThread]:
        return await self.repository.list_by_user(user_id)


    async def rename(
            self,
            thread_id: UUID,
            user_id: int,
            title: str
    ) -> ChatThread:
        async with thread_operation(thread_id):
            async with self.session.begin():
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

        # 2.读取Agent最新状态
        config = {"configurable": {"thread_id": str(thread_id)}}
        snapshot = await self.agent.aget_state(config)
        additional_infos = snapshot.values.get("additional_info", {}) or {}

        # 3.只保留用户消息和可展示的最终 AI 消息，按 AI 消息 id 关联引用来源
        messages = []
        for message in snapshot.values.get("messages", []):
            if is_internal_message(message):
                continue
            if isinstance(message, HumanMessage):
                role = "user"
            elif isinstance(message, AIMessage) and not message.tool_calls:
                role = "assistant"
            else:
                continue

            if message.text:
                messages.append(
                    ChatMessageResponse(
                        role=role,
                        content=message.text,
                        additional_info=additional_infos.get(message.id),
                    )
                )

        # 4.未处理的 interrupt 也要返回，防止刷新后确认卡片丢失
        interrupts = getattr(snapshot, "interrupts", None) or ()
        if not interrupts:
            for task in getattr(snapshot, "tasks", ()) or ():
                task_interrupts = getattr(task, "interrupts", None)
                if task_interrupts:
                    interrupts = task_interrupts
                    break

        return ChatHistoryResponse(
            thread_id=thread_id,
            messages=messages,
            interrupt=interrupts[0].value if interrupts else None,
        )

