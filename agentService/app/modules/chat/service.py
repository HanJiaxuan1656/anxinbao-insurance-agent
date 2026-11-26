from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, aclosing
from typing import Any

import anyio
from fastapi.sse import ServerSentEvent
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command

from app.agents.schemas import AdditionalInfo, InsuranceAgentContext
from app.core.exceptions import ApplicationError
from app.core.logging import get_logger
from app.infra.database import AsyncSessionFactory
from app.infra.thread_coordination import thread_operation
from app.modules.chat.schemas import ChatRequest
from app.modules.chat_thread.exceptions import ChatThreadNotFoundError
from app.modules.chat_thread.repository import ChatThreadRepository

logger = get_logger(__name__)


class ChatService:
    """Own one request's run lock, but no session during model streaming."""

    def __init__(
        self,
        agent: CompiledStateGraph,
        session_factory: Callable[..., Any] | None = None,
    ):
        self.agent = agent
        self.session_factory = session_factory or AsyncSessionFactory
        self._operation = AsyncExitStack()
        self._stream: AsyncIterator[ServerSentEvent] | None = None
        self._prepared = False

    async def prepare_chat(
        self, user_id: int, request: ChatRequest
    ) -> AsyncIterator[ServerSentEvent]:
        """Acquire ownership and validate before the HTTP response starts."""
        if self._prepared:
            raise RuntimeError("A ChatService instance can prepare only one request")
        self._prepared = True
        try:
            await self._operation.enter_async_context(
                thread_operation(request.thread_id)
            )
            async with self.session_factory() as session:
                thread = await ChatThreadRepository(session).find_owned(
                    request.thread_id, user_id
                )
                if thread is None:
                    raise ChatThreadNotFoundError
            self._stream = self._stream_events(user_id, request)
            return self._stream
        except BaseException:
            await self._release_operation()
            raise

    async def aclose(self) -> None:
        """Also release a prepared run whose iterator was never started."""
        with anyio.CancelScope(shield=True):
            try:
                if self._stream is not None:
                    stream, self._stream = self._stream, None
                    await stream.aclose()
            finally:
                await self._release_operation()

    async def _release_operation(self) -> None:
        with anyio.CancelScope(shield=True):
            await self._operation.aclose()

    async def _final_message(
        self, config: dict[str, Any], snapshot: Any | None = None
    ) -> AIMessage | None:
        """取最终落库、可展示的 AI 消息：有文本且不是工具调用消息。"""
        if snapshot is None:
            snapshot = await self.agent.aget_state(config)
        return next(
            (
                m for m in reversed(snapshot.values.get("messages", []))
                if isinstance(m, AIMessage) and m.text and not m.tool_calls
            ),
            None,
        )

    async def _persist_additional_info(
        self,
        config: dict[str, Any],
        collected_info: AdditionalInfo,
        final_message: AIMessage | None = None,
    ) -> None:
        """按最终回答的消息 id 写入引用信息；同一 id 重复写入是幂等的。"""
        if not collected_info:
            return
        if final_message is None:
            final_message = await self._final_message(config)
        if final_message is None or not final_message.id:
            return
        await self.agent.aupdate_state(
            config,
            {"additional_info": {final_message.id: collected_info}},
        )

    async def _stream_events(
        self, user_id: int, request: ChatRequest
    ) -> AsyncIterator[ServerSentEvent]:
        config: dict[str, Any] = {
            "configurable": {"thread_id": str(request.thread_id)}
        }
        collected_info: AdditionalInfo = {}
        info_persisted = False
        try:
            if request.decision is not None:
                # 恢复中断：同时把用户确认写进历史，保证刷新后与前端一致。
                action = request.decision.get("action")
                if action == "approve":
                    decision_text = "确认保存保险方案"
                elif action == "discard":
                    decision_text = "暂不生成方案，取消本次方案草稿"
                else:
                    # 调整方向要作为真实诉求进入历史，模型跳回推荐节点后才能据此重做方案。
                    reason = request.decision.get("reject_reason")
                    decision_text = (
                        f"取消保存保险方案，原因：{reason}"
                        if reason
                        else "取消保存保险方案"
                    )
                graph_input = Command(
                    resume=request.decision,
                    update={"messages": [HumanMessage(content=decision_text)]},
                )
            else:
                graph_input = {"messages": [HumanMessage(content=request.message)]}

            stream = self.agent.astream(
                graph_input,
                config,
                context=InsuranceAgentContext(user_id=user_id),
                stream_mode=["messages", "custom"],
                subgraphs=True,
            )
            streamed_text = ""

            async with aclosing(stream):
                # subgraphs=True 时事件是 (namespace, mode, payload) 三元组
                async for _, mode, payload in stream:
                    if mode == "custom":
                        # writer 写入的是 {"type": ..., "data": sources}；
                        # 前端只认裸 sources 对象，这里把 data 解包后推送。
                        sse_data = (
                            payload.get("data", payload)
                            if isinstance(payload, dict)
                            else payload
                        )
                        if isinstance(sse_data, dict):
                            collected_info.update(sse_data)
                        yield ServerSentEvent(
                            data=sse_data,
                            event="additional_info",
                        )
                        continue

                    message, metadata = payload
                    # route 节点是内部意图识别，不该把它的输出推给前端。
                    # 百炼走 function_calling 时结构化结果在 tool_calls 里、正文为空；
                    # Ollama 走 json_schema 时会把 RouteResult 的 JSON 当成正文
                    # 逐 token 吐出，形成带文本的 AIMessageChunk。下面的过滤
                    # 挡不住这种形态，所以在这里按来源节点显式排除。
                    # LangGraph messages 流的 metadata 带 langgraph_node；
                    # 实测顶层节点的 namespace 是空元组，只能按此字段判断。
                    if (metadata or {}).get("langgraph_node") == "route":
                        continue
                    # 工具调用阶段会冒出完整 AIMessage（非 chunk），
                    # 它不是最终回答，也不能用于绑定引用，跳过即可。
                    if isinstance(message, AIMessage) and not isinstance(
                        message, AIMessageChunk
                    ):
                        continue
                    if not isinstance(message, AIMessageChunk):
                        continue
                    text = message.text
                    if text:
                        streamed_text += text
                        yield ServerSentEvent(data=text, event="message")

            # interrupt 时本轮没有新的可展示回答：先把中断交给前端，
            # 并跳过无 token 兜底与引用写入，避免重推上一轮回答或污染历史引用。
            snapshot = await self.agent.aget_state(config)
            interrupts = getattr(snapshot, "interrupts", None) or ()
            if not interrupts:
                for task in getattr(snapshot, "tasks", ()) or ():
                    task_interrupts = getattr(task, "interrupts", None)
                    if task_interrupts:
                        interrupts = task_interrupts
                        break
            if interrupts:
                for item in interrupts:
                    yield ServerSentEvent(data=item.value, event="interrupt")
                # 本轮若检索过条款，引用仍按方案回答的消息 id 持久化；
                # 否则刷新后确认卡片虽在，条款来源会丢失。
                final_message = await self._final_message(config, snapshot)
                await self._persist_additional_info(config, collected_info, final_message)
                info_persisted = True
                async with self.session_factory() as session:
                    async with session.begin():
                        await ChatThreadRepository(session).touch(
                            request.thread_id, user_id
                        )
                yield ServerSentEvent(data="[DONE]", event="done")
                return

            # messages 流里的 chunk id 是模型运行 id，工具调用阶段的完整
            # AIMessage 也不是最终回答；只有最终 State 里那条有文本且非
            # 工具调用的 AI 消息，其 id 才能与历史接口返回的消息匹配。
            final_message = await self._final_message(config, snapshot)

            # 本轮没有流式 token（规则寒暄、固定回复节点等），
            # 把最终落库的 AI 消息补推一次，否则前端气泡一直空白。
            if not streamed_text and final_message:
                yield ServerSentEvent(data=final_message.text, event="message")

            # 把本轮引用按最终落库 AI 消息 id 写入 State，供刷新后恢复。
            await self._persist_additional_info(config, collected_info, final_message)
            info_persisted = True

            # This short transaction runs after the model releases its stream.
            async with self.session_factory() as session:
                async with session.begin():
                    await ChatThreadRepository(session).touch(
                        request.thread_id, user_id
                    )
            yield ServerSentEvent(data="[DONE]", event="done")
        except Exception as exc:
            logger.exception("聊天流处理失败", thread_id=str(request.thread_id))
            if isinstance(exc, ApplicationError):
                error = {"code": exc.code, "message": exc.message}
            else:
                error = {
                    "code": "CHAT_STREAM_ERROR",
                    "message": "本次对话处理失败，请稍后重试",
                }
            yield ServerSentEvent(data=error, event="error")
        finally:
            # 客户端在流式输出期间刷新/断开时，生成器会在 yield 处被关闭，
            # 上面的正常写入路径不会执行；这里 shield 保护兜底写入。
            if collected_info and not info_persisted:
                with anyio.CancelScope(shield=True):
                    try:
                        await self._persist_additional_info(config, collected_info)
                    except Exception:
                        logger.exception(
                            "兜底写入引用信息失败", thread_id=str(request.thread_id)
                        )
            await self._release_operation()
