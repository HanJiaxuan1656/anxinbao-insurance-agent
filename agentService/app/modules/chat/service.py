from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, aclosing
from typing import Any

import anyio
from fastapi.sse import ServerSentEvent
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command

from app.agents.schemas import AdditionalInfo, InsuranceAgentContext
from app.agents.intent_router import validate_user_message
from app.core.exceptions import ApplicationError
from app.core.logging import get_logger
from app.infra.database import AsyncSessionFactory
from app.infra.thread_coordination import thread_operation
from app.modules.chat.schemas import ChatRequest
from app.modules.chat_thread.exceptions import ChatThreadNotFoundError
from app.modules.chat_thread.repository import ChatThreadRepository
from app.modules.insurance_plan.confirmation import (
    StalePlanDecisionError, require_matching_draft,
)
from app.modules.human_ticket.confirmation import (
    HANDOFF_CONFIRMATION_TYPE, StaleHandoffDecisionError,
    require_matching_handoff_draft,
)

logger = get_logger(__name__)


def is_internal_message(message: Any, metadata: dict[str, Any] | None = None) -> bool:
    """Keep private model runs and server retry messages off public surfaces."""
    return bool(
        (getattr(message, "additional_kwargs", None) or {}).get("context_internal")
        or "insurance_internal" in ((metadata or {}).get("tags") or ())
    )


def _collect_additional_info(collected: AdditionalInfo, incoming: AdditionalInfo) -> None:
    """Accumulate stage transitions alongside the existing citation map."""
    collected.update({key: value for key, value in incoming.items() if key != "workflow_stage"})
    stage = incoming.get("workflow_stage")
    if isinstance(stage, dict):
        stages = collected.setdefault("workflow_stages", [])
        if not stages or stages[-1] != stage:
            stages.append(dict(stage))


def _pending_interrupts(snapshot: Any) -> tuple[Any, ...]:
    interrupts = tuple(getattr(snapshot, "interrupts", None) or ())
    if interrupts:
        return interrupts
    return tuple(
        item
        for task in getattr(snapshot, "tasks", None) or ()
        for item in getattr(task, "interrupts", None) or ()
    )


def _decision_text(decision: dict[str, Any]) -> str:
    """Use identical decision text for preflight and checkpoint history."""
    action = decision.get("action")
    if decision.get("type") == HANDOFF_CONFIRMATION_TYPE:
        if action == "approve":
            return "确认提交人工服务工单"
        if action == "discard":
            return "取消本次人工服务工单草稿"
        reason = decision.get("feedback") or decision.get("reject_reason")
        return f"请修改人工服务工单，调整意见：{reason}"
    if action == "approve":
        return "确认保存保险方案"
    if action == "discard":
        return "暂不生成方案，取消本次方案草稿"
    reason = decision.get("reject_reason") or decision.get("feedback")
    return f"取消保存保险方案，原因：{reason}" if reason else "取消保存保险方案"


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
        self._decision_snapshot: Any | None = None

    async def prepare_chat(
        self, user_id: int, request: ChatRequest
    ) -> AsyncIterator[ServerSentEvent]:
        """Acquire ownership and validate before the HTTP response starts."""
        if self._prepared:
            raise RuntimeError("A ChatService instance can prepare only one request")
        self._prepared = True
        try:
            if request.decision is None and request.message is not None:
                validate_user_message(request.message)
            elif request.decision is not None and request.decision.get("action") == "reject":
                validate_user_message(_decision_text(request.decision))
            await self._operation.enter_async_context(
                thread_operation(request.thread_id)
            )
            async with self.session_factory() as session:
                thread = await ChatThreadRepository(session).find_owned(
                    request.thread_id, user_id
                )
                if thread is None:
                    raise ChatThreadNotFoundError
            if request.decision is not None:
                # Keep the thread lock held across checkpoint validation and
                # resume. A stale tab must receive JSON 409 before SSE starts.
                snapshot = await self.agent.aget_state({
                    "configurable": {"thread_id": str(request.thread_id)}
                })
                is_handoff = request.decision.get("type") == HANDOFF_CONFIRMATION_TYPE
                if is_handoff:
                    draft_id = require_matching_handoff_draft(
                        snapshot.values.get("pending_handoff"), request.decision,
                    )
                    stale_error = StaleHandoffDecisionError
                else:
                    if request.decision.get("type") is not None:
                        raise StalePlanDecisionError
                    draft_id = require_matching_draft(
                        snapshot.values.get("pending_plan"), request.decision,
                    )
                    stale_error = StalePlanDecisionError
                if not any(
                    isinstance(getattr(item, "value", None), dict)
                    and item.value.get("draft_id") == draft_id
                    and (
                        item.value.get("type") == HANDOFF_CONFIRMATION_TYPE
                        if is_handoff else
                        item.value.get("type") is None and "plan" in item.value
                    )
                    for item in _pending_interrupts(snapshot)
                ):
                    raise stale_error
                self._decision_snapshot = snapshot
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
        self,
        config: dict[str, Any],
        snapshot: Any | None = None,
        *,
        baseline_count: int = 0,
    ) -> AIMessage | None:
        """取本轮新产生且可展示的 AI 消息：有文本且不是工具调用消息。"""
        if snapshot is None:
            snapshot = await self.agent.aget_state(config)
        messages = snapshot.values.get("messages", [])
        scoped = messages[baseline_count:] if baseline_count else messages
        return next(
            (
                m for m in reversed(scoped)
                if isinstance(m, AIMessage) and m.text and not m.tool_calls
                and not is_internal_message(m)
            ),
            None,
        )

    async def _persist_additional_info(
        self,
        config: dict[str, Any],
        collected_info: AdditionalInfo,
        final_message: AIMessage | None = None,
        *,
        baseline_count: int = 0,
    ) -> None:
        """按最终回答的消息 id 写入引用信息；同一 id 重复写入是幂等的。"""
        if not collected_info:
            return
        if final_message is None:
            final_message = await self._final_message(
                config, baseline_count=baseline_count
            )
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
        baseline_count = 0
        try:
            pre_snapshot = self._decision_snapshot
            if pre_snapshot is None:
                pre_snapshot = await self.agent.aget_state(config)
            baseline_count = len(pre_snapshot.values.get("messages", []))

            if request.decision is not None:
                # 恢复中断：同时把用户确认写进历史，保证刷新后与前端一致。
                decision_text = _decision_text(request.decision)
                graph_input = Command(
                    resume=request.decision,
                    update={"messages": [HumanMessage(
                        content=decision_text, additional_kwargs={
                            "context_decision": True,
                            "context_feedback": request.decision.get("action") == "reject",
                        },
                    )]},
                )
            else:
                graph_input = {"messages": [HumanMessage(content=request.message)]}

            streamed_text = ""
            confirmation_nodes = (
                tuple(name for name in ("confirm_plan", "confirm_handoff") if name in self.agent.nodes)
                if isinstance(self.agent, CompiledStateGraph) else ()
            )
            stream_options = {"interrupt_before": confirmation_nodes} if confirmation_nodes else {}
            while True:
                stream = self.agent.astream(
                    graph_input,
                    config,
                    context=InsuranceAgentContext(user_id=user_id),
                    stream_mode=["messages", "custom"],
                    subgraphs=True,
                    **stream_options,
                )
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
                                _collect_additional_info(collected_info, sse_data)
                                info_persisted = False
                            yield ServerSentEvent(
                                data=sse_data,
                                event="additional_info",
                            )
                            continue

                        message, metadata = payload
                        if is_internal_message(message, metadata):
                            continue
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
                        if getattr(message, "tool_call_chunks", None):
                            continue
                        text = message.text
                        if text:
                            streamed_text += text
                            yield ServerSentEvent(data=text, event="message")
                snapshot = await self.agent.aget_state(config)
                if (confirmation_nodes and not _pending_interrupts(snapshot)
                        and any(node in confirmation_nodes for node in snapshot.next)):
                    # Persist before the confirmation task creates its dynamic
                    # interrupt. Updating an already-interrupted checkpoint
                    # would replace that task and invalidate its resume token.
                    final_message = await self._final_message(
                        config, snapshot, baseline_count=baseline_count
                    )
                    await self._persist_additional_info(
                        config, collected_info, final_message, baseline_count=baseline_count
                    )
                    info_persisted = True
                    graph_input = None
                    continue
                break

            # interrupt 时本轮没有新的可展示回答：先把中断交给前端，
            # 只在本轮确实生成过新 AIMessage 时才绑定引用，避免误绑到上一轮旧消息。
            interrupts = _pending_interrupts(snapshot)
            if interrupts:
                for item in interrupts:
                    yield ServerSentEvent(data=item.value, event="interrupt")
                # 仅绑定本轮新增的 AI 消息 id，防止无新消息时覆盖上一轮历史引用。
                final_message = await self._final_message(
                    config, snapshot, baseline_count=baseline_count
                )
                if not info_persisted:
                    await self._persist_additional_info(
                        config,
                        collected_info,
                        final_message,
                        baseline_count=baseline_count,
                    )
                info_persisted = True
                async with self.session_factory() as session:
                    async with session.begin():
                        await ChatThreadRepository(session).touch(
                            request.thread_id, user_id
                        )
                yield ServerSentEvent(data="[DONE]", event="done")
                return

            # messages 流里的 chunk id 是模型运行 id，工具调用阶段的完整
            # AIMessage 也不是最终回答；只有最终 State 里本轮新生成且有文本
            # 非工具调用的 AI 消息，其 id 才能与历史接口返回的消息匹配。
            final_message = await self._final_message(
                config, snapshot, baseline_count=baseline_count
            )

            # 本轮没有流式 token（规则寒暄、固定回复节点等），
            # 把最终落库的 AI 消息补推一次，否则前端气泡一直空白。
            if not streamed_text and final_message:
                yield ServerSentEvent(data=final_message.text, event="message")

            stages = collected_info.get("workflow_stages") or []
            if stages and stages[-1].get("status") == "running":
                completed = {"workflow_stage": {
                    "stage": "stopped", "status": "completed",
                    "message": "本轮处理已结束，请查看顾问回复。",
                }}
                _collect_additional_info(collected_info, completed)
                info_persisted = False
                yield ServerSentEvent(data=completed, event="additional_info")

            # 把本轮引用按最终落库 AI 消息 id 写入 State，供刷新后恢复。
            await self._persist_additional_info(
                config,
                collected_info,
                final_message,
                baseline_count=baseline_count,
            )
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
                        await self._persist_additional_info(
                            config, collected_info, baseline_count=baseline_count
                        )
                    except Exception:
                        logger.exception(
                            "兜底写入引用信息失败", thread_id=str(request.thread_id)
                        )
            await self._release_operation()
