from collections.abc import AsyncIterator, Callable
from contextlib import AsyncExitStack, aclosing
from typing import Any

import anyio
from fastapi.sse import ServerSentEvent
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, StateSnapshot
from pydantic import ValidationError

from app.agents.schemas import AdditionalInfo, InsuranceAgentContext
from app.agents.tools import ClauseRefCounter
from app.agents.workflows.plan_guardrails import draft_claim_prefix, pending_plan_clause
from app.core.exceptions import ApplicationError
from app.core.logging import get_logger
from app.infra.checkpointer import extract_interrupts, resolve_pending_interrupts
from app.infra.database import AsyncSessionFactory
from app.infra.thread_coordination import thread_operation
from app.modules.chat.schemas import ChatRequest
from app.modules.chat_thread.exceptions import ChatThreadNotFoundError
from app.modules.chat_thread.repository import ChatThreadRepository
from app.modules.claim.schemas import (
    format_claim_validation_error,
    merge_claim_payload,
)
from app.modules.human_ticket.schemas import (
    format_handoff_validation_error,
    merge_handoff_payload,
)

logger = get_logger(__name__)

_PRODUCT_LIST_KEYS = ("candidate_products", "plan_items")


class NoPendingInterruptError(ApplicationError):
    status_code = 409
    code = "NO_PENDING_INTERRUPT"
    message = "当前没有待确认的操作"


class StaleInterruptDraftError(ApplicationError):
    status_code = 409
    code = "STALE_INTERRUPT_DRAFT"
    message = "确认信息已更新或不属于当前会话，请刷新后重试"


class InvalidHandoffPayloadError(ApplicationError):
    status_code = 422
    code = "INVALID_HANDOFF_PAYLOAD"
    message = "人工工单信息校验失败"

    def __init__(self, message: str | None = None) -> None:
        if message:
            self.message = message
        super().__init__(self.message)


class InvalidClaimPayloadError(ApplicationError):
    status_code = 422
    code = "INVALID_CLAIM_PAYLOAD"
    message = "理赔申请信息校验失败"

    def __init__(self, message: str | None = None) -> None:
        if message:
            self.message = message
        super().__init__(self.message)


def _extract_interrupt_type(interrupt_value: Any) -> str:
    """识别当前中断的业务类型，兼容未显式携带 interrupt_type 的旧方案中断。"""
    if isinstance(interrupt_value, dict):
        explicit = interrupt_value.get("interrupt_type")
        if isinstance(explicit, str) and explicit.strip():
            return explicit.strip()
        if "ticket" in interrupt_value:
            return "handoff_confirm"
        if "claim" in interrupt_value:
            return "claim_confirm"
    return "plan_confirm"


def _decision_message_text(interrupt_type: str, decision: dict[str, Any]) -> str:
    """按中断类型生成写入对话历史的决策文本。"""
    action = decision.get("action")
    if interrupt_type == "plan_confirm" and decision.get("operation") in ("update", "delete"):
        verb = "删除" if decision["operation"] == "delete" else "修改"
        return ("确认" if action == "approve" else "取消") + verb + "保险方案"
    if interrupt_type == "handoff_confirm":
        if action == "approve":
            return "确认提交人工服务工单"
        if action == "discard":
            return "暂不提交，取消本次转人工申请"
        reason = decision.get("reject_reason")
        return (
            f"继续调整人工服务申请，补充说明：{reason}"
            if reason
            else "继续调整人工服务申请"
        )

    if interrupt_type == "claim_confirm":
        if action == "approve":
            return "确认提交理赔申请"
        if action == "discard":
            return "暂不提交，取消本次理赔申请"
        return "重新调整理赔申请信息"

    if action == "approve":
        return "确认保存保险方案"
    if action == "discard":
        return "暂不生成方案，取消本次方案草稿"
    reason = decision.get("reject_reason")
    return f"取消保存保险方案，原因：{reason}" if reason else "取消保存保险方案"


def _product_entry_key(item: Any) -> tuple[str, str, str] | None:
    if not isinstance(item, dict):
        return None
    item_id = item.get("id")
    plan_id = str(item.get("plan_id") or "")
    if item_id is not None:
        return ("id", str(item_id), plan_id)
    product_id = item.get("product_id")
    if product_id is not None:
        return ("product_id", str(product_id), plan_id)
    return None


def _merge_product_entries(existing: list[Any], incoming: list[Any]) -> list[Any]:
    merged = list(existing)
    index_by_key: dict[tuple[str, str, str], int] = {}
    for index, item in enumerate(merged):
        key = _product_entry_key(item)
        if key is not None:
            index_by_key[key] = index

    for item in incoming:
        key = _product_entry_key(item)
        if key is not None and key in index_by_key:
            merged[index_by_key[key]] = item
            continue
        if key is not None:
            index_by_key[key] = len(merged)
        merged.append(item)
    return merged


def _merge_sse_additional_info(
    collected: AdditionalInfo, incoming: AdditionalInfo
) -> None:
    """合并同轮推送的附加信息，产品列表按条目标识去重追加而非整批覆盖。"""
    for key, value in incoming.items():
        if key in _PRODUCT_LIST_KEYS and isinstance(value, list):
            existing = collected.get(key)
            if isinstance(existing, list):
                collected[key] = _merge_product_entries(existing, value)
                continue
        collected[key] = value


class _ToolPreambleFilter:
    """拦截单次模型调用在 tool_call 前吐出的过渡语，避免污染流式正文。

    同一次调用（同一 message.id）开头命中纯 ASCII（如 "I'll check..."）或常见中文
    工具查询过渡语（如 "我先查询一下..."）且未超出长度上限时暂存；一旦后续出现
    tool_call_chunks，立即丢弃该过渡语。其余正常文本立即放行，不影响首字流式体验；
    若某次调用已向前端输出正文后又转入 tool_call，则标记段落分隔以防后续回答粘连。
    """

    _MAX_ASCII_BUFFER_CHARS = 160
    _MAX_ZH_PREAMBLE_CHARS = 60
    _ZH_PREAMBLE_STARTERS = (
        "我先查", "我先核", "我先检", "我先看",
        "我先帮您查", "我先帮你查", "我先为您查", "我先为你查",
        "我先帮您核", "我先帮你核", "我先为您核", "我先为你核",
        "我来查", "我来核", "我来检", "我来看",
        "我来帮您查", "我来帮你查", "我来为您查", "我来为你查",
        "我查一下", "我查询", "我核实", "我核对", "我检索",
        "我帮您查", "我帮你查", "我为您查", "我为你查",
        "让我先查", "让我查", "先帮您查", "先帮你查", "先为您查", "先为你查",
        "好的，我先查", "好的,我先查", "好的我先查",
        "好的，我来查", "好的,我来查", "好的我来查",
        "好的，我帮您查", "好的，我帮你查", "好的，我为您查", "好的，我为你查",
        "请稍等", "请稍候",
        "正在为您查", "正在为你查", "正在查询", "正在核实", "正在检索",
    )

    def __init__(self) -> None:
        self._buffers: dict[str, str] = {}
        self._flushed_runs: set[str] = set()
        self._suppressed_runs: set[str] = set()
        self._flushed_anon = False
        self._pending_paragraph_break = False
        self._ended_with_newline = True

    @staticmethod
    def _run_key(message: AIMessageChunk) -> str | None:
        run_id = getattr(message, "id", None)
        return run_id.strip() if isinstance(run_id, str) and run_id.strip() else None

    @staticmethod
    def _is_ascii_only(text: str) -> bool:
        return all(ord(ch) < 128 for ch in text)

    @classmethod
    def _matches_zh_preamble(cls, text: str) -> bool:
        stripped = text.lstrip()
        if not stripped or len(stripped) > cls._MAX_ZH_PREAMBLE_CHARS:
            return False
        return any(
            starter.startswith(stripped) or stripped.startswith(starter)
            for starter in cls._ZH_PREAMBLE_STARTERS
        )

    @classmethod
    def _should_hold(cls, combined: str) -> bool:
        if cls._is_ascii_only(combined):
            return len(combined) <= cls._MAX_ASCII_BUFFER_CHARS
        return cls._matches_zh_preamble(combined)

    @staticmethod
    def _is_finished(message: AIMessageChunk) -> bool:
        if getattr(message, "chunk_position", None) == "last":
            return True
        metadata = getattr(message, "response_metadata", None) or {}
        return bool(metadata.get("finish_reason") or metadata.get("done_reason"))

    def _emit_text(self, text: str) -> str:
        if not text:
            return ""
        if self._pending_paragraph_break:
            self._pending_paragraph_break = False
            if not self._ended_with_newline and not text.startswith("\n"):
                text = "\n\n" + text
        self._ended_with_newline = text.endswith("\n")
        return text

    def _mark_flushed(self, run_id: str | None) -> None:
        if run_id is not None:
            self._flushed_runs.add(run_id)
        else:
            self._flushed_anon = True

    def feed(self, message: AIMessageChunk) -> str:
        run_id = self._run_key(message)
        has_tool_call = bool(
            getattr(message, "tool_call_chunks", None)
            or getattr(message, "tool_calls", None)
        )
        if has_tool_call:
            if run_id is not None:
                self._buffers.pop(run_id, None)
                if run_id in self._flushed_runs and not self._ended_with_newline:
                    self._pending_paragraph_break = True
                self._flushed_runs.discard(run_id)
                self._suppressed_runs.add(run_id)
            else:
                self._buffers.pop("__anon__", None)
                if self._flushed_anon and not self._ended_with_newline:
                    self._pending_paragraph_break = True
                self._flushed_anon = False
            return ""

        if run_id is not None and run_id in self._suppressed_runs:
            return ""

        text = message.text
        if run_id is not None and run_id in self._flushed_runs:
            return self._emit_text(text)

        key = run_id or "__anon__"
        if not text:
            if key in self._buffers and self._is_finished(message):
                flushed = self._buffers.pop(key)
                self._mark_flushed(run_id)
                return self._emit_text(flushed)
            return ""

        combined = self._buffers.get(key, "") + text
        if self._is_finished(message) or not self._should_hold(combined):
            self._buffers.pop(key, None)
            self._mark_flushed(run_id)
            return self._emit_text(combined)

        self._buffers[key] = combined
        return ""

    def drain(self) -> list[str]:
        remaining = [
            self._emit_text(item) for item in self._buffers.values() if item
        ]
        self._buffers.clear()
        return [item for item in remaining if item]


_AsciiToolPreambleFilter = _ToolPreambleFilter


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
    def _final_message(
        snapshot: StateSnapshot,
        *,
        baseline_count: int = 0,
    ) -> AIMessage | None:
        """取本轮新产生且可展示的 AI 消息：有文本且不是工具调用消息。"""
        messages = snapshot.values.get("messages", [])
        scoped = messages[baseline_count:] if baseline_count else messages
        return next(
            (
                m for m in reversed(scoped)
                if isinstance(m, AIMessage) and m.text and not m.tool_calls
            ),
            None,
        )

    async def _persist_additional_info(
        self,
        config: dict[str, Any],
        collected_info: AdditionalInfo,
        snapshot: StateSnapshot,
        final_message: AIMessage | None,
    ) -> None:
        """按最终回答的消息 id 写入引用信息；同一 id 重复写入是幂等的。"""
        if not collected_info or final_message is None or not final_message.id:
            return
        update = {"additional_info": {final_message.id: collected_info}}
        # aupdate_state 按上个节点的输出重新计算路由，普通字典会丢失校验节点的动态跳转。
        if extract_interrupts(snapshot) and snapshot.next:
            await self.agent.aupdate_state(config, Command(update=update, goto=snapshot.next))
        else:
            await self.agent.aupdate_state(config, update)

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
        if not interrupts or decision.get("action") != "approve":
            return
        interrupt_value = getattr(interrupts[0], "value", None)
        interrupt_type = _extract_interrupt_type(interrupt_value)
        override = decision.get("payload")
        if interrupt_type == "handoff_confirm":
            base_ticket = (
                interrupt_value.get("ticket")
                if isinstance(interrupt_value, dict)
                else None
            )
            try:
                merge_handoff_payload(
                    base_ticket if isinstance(base_ticket, dict) else None,
                    override if isinstance(override, dict) else None,
                )
            except ValidationError as error:
                raise InvalidHandoffPayloadError(
                    format_handoff_validation_error(error)
                ) from error
            return

        if interrupt_type == "claim_confirm":
            base_claim = (
                interrupt_value.get("claim")
                if isinstance(interrupt_value, dict)
                else None
            )
            try:
                merge_claim_payload(
                    base_claim if isinstance(base_claim, dict) else None,
                    override if isinstance(override, dict) else None,
                )
            except ValidationError as error:
                raise InvalidClaimPayloadError(
                    format_claim_validation_error(error)
                ) from error

    async def _stream_events(
        self,
        user_id: int,
        request: ChatRequest,
        *,
        pre_snapshot: Any | None = None,
        pre_interrupts: tuple[Any, ...] = (),
    ) -> AsyncIterator[ServerSentEvent]:
        config: dict[str, Any] = {
            "configurable": {"thread_id": str(request.thread_id)}
        }
        collected_info: AdditionalInfo = {}
        info_persisted = False
        baseline_count = 0
        try:
            if pre_snapshot is None:
                pre_snapshot = await self.agent.aget_state(config)
            baseline_count = len(pre_snapshot.values.get("messages", []))

            wait_for_plan = False
            if request.decision is not None:
                # 恢复中断：按中断类型写回对应的确认历史，保证刷新后与前端一致。
                active_interrupts = pre_interrupts or extract_interrupts(pre_snapshot)
                interrupt_value = (
                    getattr(active_interrupts[0], "value", None)
                    if active_interrupts
                    else None
                )
                interrupt_type = _extract_interrupt_type(interrupt_value)
                # 方案重做时模型可能多次回复，只有最终结果可以展示。
                wait_for_plan = interrupt_type == "plan_confirm" and request.decision.get("action") == "reject"
                decision_text = _decision_message_text(
                    interrupt_type, request.decision
                )
                graph_input = Command(
                    resume=request.decision,
                    update={"messages": [HumanMessage(content=decision_text)]},
                )
            else:
                graph_input = {"messages": [HumanMessage(content=request.message)]}

            stream_config: dict[str, Any] = {
                "configurable": {
                    **config["configurable"],
                    # 同轮多次检索条款时按本次请求共享递增值分配编号，避免 ref-001 相互覆盖。
                    "clause_ref_counter": ClauseRefCounter(),
                }
            }
            stream = self.agent.astream(
                graph_input,
                stream_config,
                context=InsuranceAgentContext(
                    user_id=user_id, thread_id=request.thread_id
                ),
                stream_mode=["messages", "custom"],
                subgraphs=True,
            )
            streamed_text = ""
            preamble_filter = _ToolPreambleFilter()
            pending_clause = ""

            async with aclosing(stream):
                # subgraphs=True 时事件是 (namespace, mode, payload) 三元组
                async for namespace, mode, payload in stream:
                    if mode == "custom":
                        if isinstance(payload, dict) and payload.get("type") == "plan_draft_pending":
                            wait_for_plan = True
                            continue
                        # writer 写入的是 {"type": ..., "data": sources}；
                        # 前端只认裸 sources 对象，这里把 data 解包后推送。
                        sse_data = (
                            payload.get("data", payload)
                            if isinstance(payload, dict)
                            else payload
                        )
                        if isinstance(sse_data, dict):
                            _merge_sse_additional_info(collected_info, sse_data)
                        yield ServerSentEvent(
                            data=sse_data,
                            event="additional_info",
                        )
                        continue

                    if wait_for_plan:
                        # 草稿话术可能跨多个 token，必须等父图核验结束后再显示。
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
                    text = preamble_filter.feed(message)
                    is_advisor = (metadata or {}).get("langgraph_node") == "recommendation_plan" or (
                        namespace and namespace[0].split(":", 1)[0] == "recommendation_plan"
                    )
                    if is_advisor and text:
                        # 模型漏调工具时没有 plan_draft_pending 事件。先挡住未经核验的成功提示。
                        text = pending_clause + text
                        if draft_claim_prefix(text) is not None:
                            wait_for_plan = True
                            continue
                        if pending_plan_clause(text):
                            pending_clause = text
                            continue
                        pending_clause = ""
                    if text:
                        streamed_text += text
                        yield ServerSentEvent(data=text, event="message")

            if not wait_for_plan:
                if pending_clause:
                    streamed_text += pending_clause
                    yield ServerSentEvent(data=pending_clause, event="message")
                for leftover in preamble_filter.drain():
                    streamed_text += leftover
                    yield ServerSentEvent(data=leftover, event="message")

            # 只使用本轮新增的非工具消息，让实时回答、刷新后的历史和引用都指向同一条文本。
            snapshot = await self.agent.aget_state(config)
            interrupts = extract_interrupts(snapshot)
            final_message = self._final_message(snapshot, baseline_count=baseline_count)
            if final_message and (wait_for_plan or (not interrupts and not streamed_text)):
                remaining = final_message.text.removeprefix(streamed_text)
                if remaining:
                    yield ServerSentEvent(data=remaining, event="message")
            for item in interrupts:
                yield ServerSentEvent(data=item.value, event="interrupt")

            # 把本轮引用按最终落库 AI 消息 id 写入 State，供刷新后恢复。
            await self._persist_additional_info(
                config, collected_info, snapshot, final_message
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
                error = {
                    "status": exc.status_code,
                    "code": exc.code,
                    "message": exc.message,
                }
            else:
                error = {
                    "status": 500,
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
                        snapshot = await self.agent.aget_state(config)
                        final_message = self._final_message(snapshot, baseline_count=baseline_count)
                        await self._persist_additional_info(
                            config, collected_info, snapshot, final_message
                        )
                    except Exception:
                        logger.exception(
                            "兜底写入引用信息失败", thread_id=str(request.thread_id)
                        )
            await self._release_operation()
