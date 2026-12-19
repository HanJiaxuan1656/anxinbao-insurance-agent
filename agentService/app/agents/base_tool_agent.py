"""复用型工具调用子图基类：统一处理流式 chunk 聚合、前置过渡语对齐、轮次熔断与图内引用落盘。"""

from collections.abc import Sequence
from contextlib import AsyncExitStack
from typing import Annotated, Any, NotRequired, TypedDict
from uuid import uuid4

from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    AnyMessage,
    SystemMessage,
)
from langchain_core.tools import BaseTool
from app.agents.evidence import filter_tools, guarded
from langgraph.graph import END, START, StateGraph, add_messages
from langgraph.prebuilt import ToolNode

from app.agents.schemas import (
    AdditionalInfo,
    DraftKind,
    InsuranceAgentContext,
    PendingDraft,
    RetryKind,
    RetryState,
    merge_additional_info,
)
from app.agents.stream_adapter import ToolPreambleFilter
from app.agents.workflows.common import (
    build_dialogue_context,
    current_turn_tool_rounds,
    extract_turn_clause_sources,
    get_pending_draft,
    get_retry_state,
)
from app.core.llm import register_client_cleanup
from app.core.logging import get_logger

logger = get_logger(__name__)


class ToolAgentState(TypedDict):
    """通用工具子图窄状态：消息列表、统一草稿、重试状态与消息引用映射。"""

    messages: Annotated[list[AnyMessage], add_messages]
    pending_draft: NotRequired[PendingDraft | None]
    retry_state: NotRequired[RetryState | None]
    additional_info: NotRequired[
        Annotated[dict[str, AdditionalInfo], merge_additional_info]
    ]


class BaseToolAgent:
    """带工具循环的子图基类，封装 Claim / Handoff 等专职工作流的共同执行逻辑。"""

    def __init__(
        self,
        *,
        model: Any,
        tools: Sequence[BaseTool],
        system_prompt: str,
        retry_kind: RetryKind,
        draft_kind: DraftKind,
        node_name: str,
        fallback_reply: str,
        tool_limit_reply: str,
        max_tool_rounds: int,
        strip_refs: bool = False,
        log_label: str = "工具子图节点",
        resources: AsyncExitStack | None = None,
    ) -> None:
        self.model = model
        register_client_cleanup(self.model, resources)
        self.tools = list(tools)
        self.tool_names = frozenset(tool.name for tool in self.tools)
        self.model_with_tools = self.model.bind_tools(self.tools)
        self.system_prompt = system_prompt
        self.retry_kind = retry_kind
        self.draft_kind = draft_kind
        self.node_name = node_name
        self.fallback_reply = fallback_reply
        self.tool_limit_reply = tool_limit_reply
        self.max_tool_rounds = max_tool_rounds
        self.strip_refs = strip_refs
        self.log_label = log_label

    async def run_step(self, state: ToolAgentState | dict[str, Any]) -> dict[str, Any]:
        """执行单轮模型推理：内置工具熔断、流式/历史一致性控制与图内引用落盘。"""
        raw_messages = state.get("messages", [])
        if current_turn_tool_rounds(raw_messages) >= self.max_tool_rounds:
            logger.warning(
                f"{self.log_label}工具调用达到单轮上限，停止继续重试",
                max_rounds=self.max_tool_rounds,
            )
            limit_id = f"lc_run--{uuid4()}"
            limit_msg = AIMessage(id=limit_id, content=self.tool_limit_reply)
            result: dict[str, Any] = {
                "messages": [limit_msg],
                "retry_state": None,
            }
            sources = extract_turn_clause_sources(raw_messages)
            if sources:
                result["additional_info"] = {limit_id: sources}
            return result

        retry_state = get_retry_state(state, self.retry_kind)
        dialogue = build_dialogue_context(
            raw_messages,
            allowed_tool_names=self.tool_names,
            strip_refs=self.strip_refs,
            retry_state=retry_state,
        )
        merged: AIMessageChunk | None = None
        selected = filter_tools(self.tools)
        model = self.model_with_tools if len(selected) == len(self.tools) else self.model.bind_tools(selected)
        async for chunk in model.astream(
            [SystemMessage(content=self.system_prompt), *dialogue]
        ):
            merged = chunk if merged is None else merged + chunk

        if merged is None:
            response = AIMessage(id=f"lc_run--{uuid4()}", content=self.fallback_reply)
        else:
            tool_calls = list(getattr(merged, "tool_calls", None) or [])
            if tool_calls:
                # 若文本未触发流式前置过滤（例如实质性前缀），保留文本确保刷新历史与流式一致；
                # 若属于英文或中文查询过渡语，则清空避免污染历史。
                text = (
                    ""
                    if ToolPreambleFilter.is_suppressed_tool_text(merged.text)
                    else merged.text
                )
            else:
                text = merged.text or self.fallback_reply

            msg_id = getattr(merged, "id", None) or f"lc_run--{uuid4()}"
            response = AIMessage(
                id=msg_id,
                content=text,
                tool_calls=tool_calls,
                additional_kwargs=dict(getattr(merged, "additional_kwargs", None) or {}),
                response_metadata=dict(getattr(merged, "response_metadata", None) or {}),
            )

        logger.info(
            f"{self.log_label}响应完成",
            has_tool_calls=bool(response.tool_calls),
        )
        if "query_product_clause" in self.tool_names:
            response = guarded(raw_messages, response)
        next_retry: RetryState | None = None
        if response.tool_calls and retry_state is not None:
            next_retry = {
                "kind": self.retry_kind,
                "count": int(retry_state.get("count") or 0),
                "hint": None,
            }

        update: dict[str, Any] = {
            "messages": [response],
            "retry_state": next_retry,
        }
        if not response.tool_calls and response.id:
            sources = extract_turn_clause_sources(raw_messages)
            if sources:
                update["additional_info"] = {response.id: sources}
        return update

    def _route_after_model(self, state: ToolAgentState) -> str:
        messages = state.get("messages", [])
        if messages and isinstance(messages[-1], AIMessage) and messages[-1].tool_calls:
            return "tools"
        return END

    def _route_after_tools(self, state: ToolAgentState) -> str:
        if get_pending_draft(state, self.draft_kind):
            return END
        return self.node_name

    def build(self, *, checkpointer: bool | object = False):
        builder = StateGraph(ToolAgentState, context_schema=InsuranceAgentContext)
        builder.add_node(self.node_name, self.run_step)
        builder.add_node("tools", ToolNode(self.tools))
        builder.add_edge(START, self.node_name)
        builder.add_conditional_edges(
            self.node_name,
            self._route_after_model,
            {"tools": "tools", END: END},
        )
        builder.add_conditional_edges(
            "tools",
            self._route_after_tools,
            {self.node_name: self.node_name, END: END},
        )
        return builder.compile(checkpointer=checkpointer)
