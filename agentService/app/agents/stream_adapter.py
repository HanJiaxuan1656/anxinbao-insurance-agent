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
from app.common.text_filters import ToolPreambleFilter
from app.core.logging import get_logger
from app.infra.checkpointer import extract_interrupts

logger = get_logger(__name__)

_ToolPreambleFilter = ToolPreambleFilter
_AsciiToolPreambleFilter = ToolPreambleFilter

_PRODUCT_LIST_KEYS = ("candidate_products", "plan_items")
_INTERNAL_SILENT_NODES = frozenset({"route"})
_ADVISOR_NODE = "recommendation_plan"


@dataclass(slots=True, frozen=True)
class StreamTextDelta:
    """向外输出的纯文本流式片段。"""

    text: str


@dataclass(slots=True, frozen=True)
class StreamTextReplace:
    """当后置中间件改写或撤回已流出的回复时，覆盖前端当前气泡文本。"""

    text: str


@dataclass(slots=True, frozen=True)
class StreamAdditionalInfo:
    """向外推送的附加结构化信息（如条款引用来源、候选产品等）。"""

    data: Any


@dataclass(slots=True, frozen=True)
class StreamInterrupt:
    """需要用户确认的人机协同中断载荷。"""

    value: Any


StreamEvent = StreamTextDelta | StreamTextReplace | StreamAdditionalInfo | StreamInterrupt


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

        wait_for_plan = self._defer_output
        wait_for_evidence = False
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
                        # 先发原文，正文等证据校验完成再发，避免先展示错误金额再替换。
                        if any(key.startswith("ref-") for key in sse_data):
                            wait_for_evidence = True
                    yield StreamAdditionalInfo(data=sse_data)
                    continue

                if wait_for_plan or wait_for_evidence:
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

        if not wait_for_plan and not wait_for_evidence:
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
        final_text = final_message.text if final_message else ""
        if streamed_text:
            if final_text.startswith(streamed_text):
                remaining = final_text.removeprefix(streamed_text)
                if remaining:
                    yield StreamTextDelta(text=remaining)
            else:
                # 证据核验或方案护栏在收尾阶段改写/撤回了此前流出的文本，通知前端原子替换气泡。
                yield StreamTextReplace(text=final_text)
        elif final_message and (wait_for_plan or not interrupts):
            if final_text:
                yield StreamTextDelta(text=final_text)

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
