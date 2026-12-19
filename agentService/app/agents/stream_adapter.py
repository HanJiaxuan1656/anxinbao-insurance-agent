"""Agent 流式输出适配器：封装节点过滤、前导过渡语拦截、草稿话术守卫与引用持久化。"""

from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass
from typing import Any

from langchain_core.messages import AIMessage, AIMessageChunk
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, StateSnapshot

from app.agents.schemas import AdditionalInfo, InsuranceAgentContext
from app.agents.tools import ClauseRefCounter
from app.agents.workflows.interrupt_specs import should_defer_interrupt_stream
from app.agents.workflows.plan_guardrails import draft_claim_prefix, pending_plan_clause
from app.core.logging import get_logger
from app.core.capabilities import capabilities
from app.agents.evidence import SENSITIVE
from app.infra.checkpointer import extract_interrupts

logger = get_logger(__name__)

_PRODUCT_LIST_KEYS = ("candidate_products", "plan_items")
_INTERNAL_SILENT_NODES = frozenset({"route"})
_ADVISOR_NODE = "recommendation_plan"


@dataclass(slots=True, frozen=True)
class StreamTextDelta:
    """向外输出的纯文本流式片段。"""

    text: str


@dataclass(slots=True, frozen=True)
class StreamAdditionalInfo:
    """向外推送的附加结构化信息（如条款引用来源、候选产品等）。"""

    data: Any


@dataclass(slots=True, frozen=True)
class StreamInterrupt:
    """需要用户确认的人机协同中断载荷。"""

    value: Any


StreamEvent = StreamTextDelta | StreamAdditionalInfo | StreamInterrupt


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

    @classmethod
    def is_suppressed_tool_text(cls, text: str) -> bool:
        """判断整段工具前置文本是否会被流式前置过滤器拦截丢弃，确保检查点与流式输出一致。"""
        stripped = (text or "").strip()
        if not stripped:
            return True
        return cls._should_hold(text)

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


ToolPreambleFilter = _ToolPreambleFilter
_AsciiToolPreambleFilter = _ToolPreambleFilter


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


def merge_additional_info(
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


class AgentStreamRun:
    """管理单次对话流的状态消费、内容过滤以及引用信息兜底持久化。"""

    def __init__(
        self,
        agent: CompiledStateGraph,
        graph_input: Any,
        config: dict[str, Any],
        *,
        context: InsuranceAgentContext,
        baseline_count: int = 0,
        defer_output: bool = False,
    ) -> None:
        self._agent = agent
        self._graph_input = graph_input
        self._config = config
        self._context = context
        self._baseline_count = baseline_count
        self._defer_output = defer_output
        self._collected_info: AdditionalInfo = {}
        self._info_persisted = False

    @property
    def has_unpersisted_info(self) -> bool:
        return bool(self._collected_info) and not self._info_persisted

    @staticmethod
    def _is_advisor_chunk(
        namespace: tuple[str, ...], metadata: dict[str, Any] | None
    ) -> bool:
        node_name = (metadata or {}).get("langgraph_node")
        if node_name == _ADVISOR_NODE:
            return True
        return bool(namespace) and namespace[0].split(":", 1)[0] == _ADVISOR_NODE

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
                message
                for message in reversed(scoped)
                if isinstance(message, AIMessage)
                and message.text
                and not message.tool_calls
            ),
            None,
        )

    async def _persist_additional_info(
        self,
        snapshot: StateSnapshot,
        final_message: AIMessage | None,
    ) -> None:
        """按最终回答的消息 id 写入引用信息；若图内节点已落盘相同引用则跳过，避免无谓拆出 update 检查点。"""
        if not self._collected_info or final_message is None or not final_message.id:
            return
        values = getattr(snapshot, "values", None) or {}
        persisted_map = values.get("additional_info") if isinstance(values, dict) else None
        existing = (
            persisted_map.get(final_message.id)
            if isinstance(persisted_map, dict)
            else None
        )
        if isinstance(existing, dict) and all(
            existing.get(key) == value for key, value in self._collected_info.items()
        ):
            return

        update = {"additional_info": {final_message.id: self._collected_info}}
        # aupdate_state 按上个节点的输出重新计算路由，带中断时需要显式保留 snapshot.next。
        if extract_interrupts(snapshot) and snapshot.next:
            await self._agent.aupdate_state(
                self._config, Command(update=update, goto=snapshot.next)
            )
        else:
            await self._agent.aupdate_state(self._config, update)

    async def flush_additional_info(self) -> None:
        """在流提前关闭时补写本轮已收集的结构化引用信息。"""
        if not self.has_unpersisted_info:
            return
        try:
            snapshot = await self._agent.aget_state(self._config)
            final_message = self._final_message(
                snapshot, baseline_count=self._baseline_count
            )
            await self._persist_additional_info(snapshot, final_message)
            self._info_persisted = True
        except Exception:
            logger.exception(
                "兜底写入引用信息失败", thread_id=str(self._context.thread_id)
            )

    async def events(self) -> AsyncIterator[StreamEvent]:
        stream_config: dict[str, Any] = {
            **self._config,
            "configurable": {
                **self._config.get("configurable", {}),
                # 同轮多次检索条款时按本次请求共享递增值分配编号，避免 ref-001 相互覆盖。
                "clause_ref_counter": ClauseRefCounter(),
            },
        }
        stream = self._agent.astream(
            self._graph_input,
            stream_config,
            context=self._context,
            stream_mode=["messages", "custom"],
            subgraphs=True,
        )

        inputs = self._graph_input.get("messages", []) if isinstance(self._graph_input, dict) else []
        wait_for_plan = self._defer_output or bool(
            inputs and SENSITIVE.search(getattr(inputs[-1], "text", ""))
        )
        streamed_text = ""
        preamble_filter = _ToolPreambleFilter()
        pending_clause = ""

        async with aclosing(stream):
            async for namespace, mode, payload in stream:
                if mode == "custom":
                    if isinstance(payload, dict) and payload.get("type") == "plan_draft_pending":
                        wait_for_plan = True
                        continue
                    sse_data = (
                        payload.get("data", payload)
                        if isinstance(payload, dict)
                        else payload
                    )
                    if isinstance(sse_data, dict):
                        merge_additional_info(self._collected_info, sse_data)
                    yield StreamAdditionalInfo(data=sse_data)
                    continue

                # Tool workflows can emit model tokens before the middleware validates them.
                if capabilities.retrieval is not None:
                    node = (payload[1] or {}).get("langgraph_node")
                    root = namespace[0].split(":", 1)[0] if namespace else node
                    if root in {"recommendation_plan", "claim"} or node == "recommendation_plan":
                        wait_for_plan = True
                if wait_for_plan:
                    # 草稿话术可能跨多个 token，必须等父图核验结束后再显示。
                    continue

                message, metadata = payload
                if (metadata or {}).get("langgraph_node") in _INTERNAL_SILENT_NODES:
                    continue
                if isinstance(message, AIMessage) and not isinstance(
                    message, AIMessageChunk
                ):
                    continue
                if not isinstance(message, AIMessageChunk):
                    continue

                text = preamble_filter.feed(message)
                if self._is_advisor_chunk(namespace, metadata) and text:
                    # 模型漏调工具时没有 plan_draft_pending 事件，先挡住未经核验的草稿提示。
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
                    yield StreamTextDelta(text=text)

        if not wait_for_plan:
            if pending_clause:
                streamed_text += pending_clause
                yield StreamTextDelta(text=pending_clause)
            for leftover in preamble_filter.drain():
                streamed_text += leftover
                yield StreamTextDelta(text=leftover)

        snapshot = await self._agent.aget_state(self._config)
        interrupts = extract_interrupts(snapshot)
        final_message = self._final_message(
            snapshot, baseline_count=self._baseline_count
        )
        if final_message and (wait_for_plan or (not interrupts and not streamed_text)):
            remaining = final_message.text.removeprefix(streamed_text)
            if remaining:
                yield StreamTextDelta(text=remaining)

        for item in interrupts:
            yield StreamInterrupt(value=item.value)

        await self._persist_additional_info(snapshot, final_message)
        self._info_persisted = True


    async def __aiter__(self) -> AsyncIterator[StreamEvent]:
        async with aclosing(self.events()) as stream_events:
            async for item in stream_events:
                yield item


class AgentStreamAdapter:
    """将 LangGraph 底层运行时事件适配为面向传输层的标准对话流事件。"""

    def __init__(self, agent: CompiledStateGraph) -> None:
        self._agent = agent

    @staticmethod
    def should_defer_on_resume(
        interrupt_type: str, decision: dict[str, Any] | None
    ) -> bool:
        """判断恢复中断后是否需要先等待图节点校验完成再放行正文流。"""
        return should_defer_interrupt_stream(interrupt_type, decision)

    def open_stream(
        self,
        graph_input: Any,
        config: dict[str, Any],
        *,
        context: InsuranceAgentContext,
        baseline_count: int = 0,
        defer_output: bool = False,
    ) -> AgentStreamRun:
        return AgentStreamRun(
            self._agent,
            graph_input,
            config,
            context=context,
            baseline_count=baseline_count,
            defer_output=defer_output,
        )
