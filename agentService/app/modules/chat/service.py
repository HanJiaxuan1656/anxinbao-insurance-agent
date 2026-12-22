from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, aclosing
from time import monotonic
from typing import Any

import anyio
from fastapi.sse import ServerSentEvent
from langchain_core.messages import HumanMessage
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command
from pydantic import ValidationError

from app.agents.schemas import InsuranceAgentContext
from app.agents.stream_adapter import (
    AgentStreamAdapter,
    StreamAdditionalInfo,
    StreamInterrupt,
    StreamTextDelta,
    StreamTextReplace,
)
from app.agents.workflows.interrupt_specs import (
    InvalidClaimPayloadError,
    InvalidHandoffPayloadError,
    extract_interrupt_type as _extract_interrupt_type,
    format_decision_message as _decision_message_text,
    validate_interrupt_decision,
)
from app.core.exceptions import ApplicationError
from app.core.tracing import ToolTiming
from app.core.capabilities import capabilities
from psycopg import OperationalError
from app.core.logging import get_logger
from app.infra.checkpointer import extract_interrupts, resolve_pending_interrupts
from app.infra.database import AsyncSessionFactory
from app.infra.thread_coordination import thread_operation
from app.modules.chat.schemas import ChatRequest
from app.usecases.factories import build_chat_thread_service

logger = get_logger(__name__)


class NoPendingInterruptError(ApplicationError):
    status_code = 409
    code = "NO_PENDING_INTERRUPT"
    message = "当前没有待确认的操作"


class StaleInterruptDraftError(ApplicationError):
    status_code = 409
    code = "STALE_INTERRUPT_DRAFT"
    message = "确认信息已更新或不属于当前会话，请刷新后重试"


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
                await build_chat_thread_service(session).ensure_owned(
                    request.thread_id, user_id
                )
            pre_snapshot = None
            pre_interrupts: tuple[Any, ...] = ()
            if request.decision is not None:
                config: dict[str, Any] = {
                    "configurable": {"thread_id": str(request.thread_id)}
                }
                pre_snapshot, pre_interrupts = await resolve_pending_interrupts(
                    self.agent, config
                )
                self._validate_pending_interrupt(pre_interrupts, request.decision)
                self._validate_decision_payload(pre_interrupts, request.decision)
            self._stream = self._stream_events(
                user_id,
                request,
                pre_snapshot=pre_snapshot,
                pre_interrupts=pre_interrupts,
            )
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

    @staticmethod
    def _validate_pending_interrupt(
        interrupts: tuple[Any, ...], decision: dict[str, Any]
    ) -> None:
        if not interrupts:
            raise NoPendingInterruptError
        interrupt_value = getattr(interrupts[0], "value", None)
        active_draft_id = (
            interrupt_value.get("draft_id")
            if isinstance(interrupt_value, dict)
            else None
        )
        change = interrupt_value.get("change") if isinstance(interrupt_value, dict) else None
        if not change and decision.get("operation") is not None:
            raise StaleInterruptDraftError
        if change and (
            decision.get("operation") != change["operation"]
            or decision.get("action") not in ("approve", "discard")
        ):
            raise StaleInterruptDraftError
        submitted_draft_id = decision.get("draft_id")
        if active_draft_id is not None and (
            submitted_draft_id is None
            or str(submitted_draft_id) != str(active_draft_id)
        ):
            raise StaleInterruptDraftError
        if active_draft_id is None and submitted_draft_id is not None:
            raise StaleInterruptDraftError

    @staticmethod
    def _validate_decision_payload(
        interrupts: tuple[Any, ...], decision: dict[str, Any]
    ) -> None:
        validate_interrupt_decision(interrupts, decision)

    async def _stream_events(
        self,
        user_id: int,
        request: ChatRequest,
        *,
        pre_snapshot: Any | None = None,
        pre_interrupts: tuple[Any, ...] = (),
    ) -> AsyncIterator[ServerSentEvent]:
        config: dict[str, Any] = {
            "configurable": {"thread_id": str(request.thread_id)},
            "callbacks": [ToolTiming()],
        }
        stream_run = None
        try:
            if pre_snapshot is None:
                pre_snapshot = await self.agent.aget_state(config)
            baseline_count = len(pre_snapshot.values.get("messages", []))

            defer_output = False
            if request.decision is not None:
                # 恢复中断：按中断类型写回对应的确认历史，保证刷新后与前端一致。
                active_interrupts = pre_interrupts or extract_interrupts(pre_snapshot)
                interrupt_value = (
                    getattr(active_interrupts[0], "value", None)
                    if active_interrupts
                    else None
                )
                interrupt_type = _extract_interrupt_type(interrupt_value)
                defer_output = AgentStreamAdapter.should_defer_on_resume(
                    interrupt_type, request.decision
                )
                decision_text = _decision_message_text(
                    interrupt_type, request.decision
                )
                graph_input: Any = Command(
                    resume=request.decision,
                    update={"messages": [HumanMessage(content=decision_text)]},
                )
            else:
                graph_input = {"messages": [HumanMessage(content=request.message)]}

            adapter = AgentStreamAdapter(self.agent)
            stream_run = adapter.open_stream(
                graph_input,
                config,
                context=InsuranceAgentContext(
                    user_id=user_id, thread_id=request.thread_id
                ),
                baseline_count=baseline_count,
                defer_output=defer_output,
            )

            async with aclosing(stream_run.events()) as events:
                async for event in events:
                    if isinstance(event, StreamAdditionalInfo):
                        yield ServerSentEvent(data=event.data, event="additional_info")
                    elif isinstance(event, StreamTextDelta):
                        yield ServerSentEvent(data=event.text, event="message")
                    elif isinstance(event, StreamTextReplace):
                        yield ServerSentEvent(data=event.text, event="replace")
                    elif isinstance(event, StreamInterrupt):
                        yield ServerSentEvent(data=event.value, event="interrupt")

            # 短事务在模型流释放后再开启，避免长流式响应占用数据库连接。
            async with self.session_factory() as session:
                await build_chat_thread_service(session).touch(
                    request.thread_id, user_id
                )
            yield ServerSentEvent(data="[DONE]", event="done")
        except Exception as exc:
            logger.error("聊天流处理失败", kind=type(exc).__name__)
            if isinstance(exc, OperationalError):
                capabilities.pause_chat()
            if isinstance(exc, ApplicationError):
                error = {
                    "status": exc.status_code,
                    "code": exc.code,
                    "message": exc.message,
                }
            elif capabilities.retry_at > monotonic():
                error = {"status": 503, "code": "CHAT_UNAVAILABLE",
                         "message": "智能顾问暂不可用。请先核对会话记录和办理状态，避免重复提交。"}
            else:
                error = {
                    "status": 500,
                    "code": "CHAT_STREAM_ERROR",
                    "message": "本次对话处理失败，请稍后重试",
                }
            yield ServerSentEvent(data=error, event="error")
        finally:
            # 客户端在流式输出期间刷新/断开时，生成器会在 yield 处被关闭，由适配层兜底补写。
            if stream_run is not None and stream_run.has_unpersisted_info:
                with anyio.CancelScope(shield=True):
                    await stream_run.flush_additional_info()
            await self._release_operation()
