"""各工作流共用的消息投影、内部重试提示注入与标识解析。"""

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any
from uuid import UUID, uuid4

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langgraph.runtime import Runtime

from app.agents.schemas import (
    AdditionalInfo,
    DraftKind,
    InsuranceAgentContext,
    PendingDraft,
    RetryKind,
    RetryState,
)
from app.core.config import settings

_REF_MARKER_PATTERN = re.compile(r"\[ref-\d+\]", re.IGNORECASE)


def strip_ref_markers(text: str) -> str:
    """移除传给模型的历史文本中的旧引用标记，避免后续轮次直接复用未检索的编号。"""
    return _REF_MARKER_PATTERN.sub("", text).strip()


def last_real_user_index(messages: list[BaseMessage]) -> int:
    for index in range(len(messages) - 1, -1, -1):
        msg = messages[index]
        if isinstance(msg, HumanMessage) and not msg.additional_kwargs.get(
            "internal_instruction"
        ):
            return index
    return -1


def current_turn_tool_rounds(messages: Sequence[BaseMessage]) -> int:
    """统计本轮用户消息之后已发起的工具调用轮次，防止模型死循环重试。"""
    msg_list = list(messages)
    idx = last_real_user_index(msg_list)
    scoped = msg_list[idx:] if idx >= 0 else msg_list
    return sum(
        1 for msg in scoped if isinstance(msg, AIMessage) and bool(msg.tool_calls)
    )


def extract_turn_clause_sources(messages: Sequence[BaseMessage]) -> AdditionalInfo:
    """从当前用户轮次的 query_product_clause 工具消息中提取引用来源映射。"""
    msg_list = list(messages)
    idx = last_real_user_index(msg_list)
    scoped = msg_list[idx:] if idx >= 0 else msg_list
    sources: AdditionalInfo = {}
    for msg in scoped:
        if not isinstance(msg, ToolMessage) or msg.name != "query_product_clause":
            continue
        raw_content = msg.content if isinstance(msg.content, str) else msg.text
        if not raw_content:
            continue
        try:
            parsed = json.loads(raw_content)
        except (TypeError, ValueError):
            continue
        if isinstance(parsed, dict):
            sources.update(parsed)
    return sources


def _message_char_len(message: BaseMessage) -> int:
    text = message.text if isinstance(message.text, str) else str(message.content or "")
    extra = 0
    if isinstance(message, AIMessage) and message.tool_calls:
        extra = len(json.dumps(message.tool_calls, ensure_ascii=False, default=str))
    return len(text) + extra


def _trim_history_segments(
    history: list[BaseMessage],
    *,
    max_turns: int,
    max_chars: int,
    current_chars: int,
) -> list[BaseMessage]:
    """按完整用户轮次从新到旧裁剪历史消息，保证当前轮次与工具链不被截断。"""
    if not history:
        return []
    # 按真实 HumanMessage 切分为历史轮次（开头的无主 AI 消息并入首段）。
    turns: list[list[BaseMessage]] = []
    for msg in history:
        if isinstance(msg, HumanMessage) or not turns:
            turns.append([msg])
        else:
            turns[-1].append(msg)

    kept_turns: list[list[BaseMessage]] = []
    used_chars = current_chars
    for turn in reversed(turns):
        if len(kept_turns) >= max_turns:
            break
        turn_chars = sum(_message_char_len(msg) for msg in turn)
        if kept_turns and used_chars + turn_chars > max_chars:
            break
        if not kept_turns and used_chars + turn_chars > max_chars:
            # 即使单轮历史超预算，仍优先裁剪而非挤爆上下文（当前轮次始终保留）。
            break
        kept_turns.append(turn)
        used_chars += turn_chars

    kept_turns.reverse()
    return [msg for turn in kept_turns for msg in turn]


def build_dialogue_context(
    messages: list[BaseMessage],
    *,
    allowed_tool_names: Iterable[str] = (),
    strip_refs: bool = False,
    retry_state: RetryState | None = None,
    retry_anchor: int | None = None,
    hint_id: str | None = None,
    max_history_turns: int | None = None,
    max_history_chars: int | None = None,
) -> list[BaseMessage]:
    """统一消息投影：隔离历史子图工具链与旧引用角标，按窗口/预算裁剪历史，并临时注入重试提示。"""
    allowed = frozenset(allowed_tool_names)
    last_user_idx = last_real_user_index(messages)
    anchor = (
        max(0, min(retry_anchor, len(messages)))
        if retry_anchor is not None and retry_state
        else len(messages)
    )
    history_cleaned: list[BaseMessage] = []
    current_cleaned: list[BaseMessage] = []
    allowed_call_ids: set[str] = set()
    retry_injected = False

    def inject_retry_prompt(target: list[BaseMessage]) -> None:
        nonlocal retry_injected
        if retry_injected or not retry_state:
            return
        retry_injected = True
        failed_reply = retry_state.get("failed_reply")
        if failed_reply:
            target.append(AIMessage(content=failed_reply))
        hint = retry_state.get("hint")
        if hint:
            target.append(
                HumanMessage(id=hint_id or f"retry-{uuid4().hex}", content=hint)
            )

    for index, message in enumerate(messages):
        in_current_turn = last_user_idx >= 0 and index >= last_user_idx
        target = current_cleaned if in_current_turn else history_cleaned
        if index == anchor:
            inject_retry_prompt(current_cleaned if last_user_idx >= 0 and index >= last_user_idx else history_cleaned)
        if not in_current_turn or not allowed:
            if (
                isinstance(message, HumanMessage)
                and not message.additional_kwargs.get("internal_instruction")
            ):
                target.append(message)
            elif (
                isinstance(message, AIMessage)
                and not message.tool_calls
                and message.text
                and not message.additional_kwargs.get("internal_instruction")
            ):
                text = strip_ref_markers(message.text) if strip_refs else message.text
                if text:
                    target.append(
                        AIMessage(content=text) if strip_refs else message
                    )
            continue

        if isinstance(message, HumanMessage):
            if not message.additional_kwargs.get("internal_instruction"):
                target.append(message)
        elif isinstance(message, AIMessage):
            if message.tool_calls:
                valid_calls = [
                    call
                    for call in message.tool_calls
                    if call.get("name") in allowed
                ]
                if not valid_calls:
                    continue
                for call in valid_calls:
                    call_id = call.get("id")
                    if call_id:
                        allowed_call_ids.add(str(call_id))
                target.append(AIMessage(content="", tool_calls=valid_calls))
            elif message.text and not message.additional_kwargs.get(
                "internal_instruction"
            ):
                target.append(message)
        elif isinstance(message, ToolMessage):
            if message.tool_call_id and str(message.tool_call_id) in allowed_call_ids:
                target.append(message)

    inject_retry_prompt(current_cleaned)

    turns_limit = (
        settings.llm.max_history_turns if max_history_turns is None else max_history_turns
    )
    chars_limit = (
        settings.llm.max_history_chars if max_history_chars is None else max_history_chars
    )
    if last_user_idx < 0:
        # 没有真实用户消息时按整体序列裁剪（保留最新非空片段）
        current_chars = 0
        kept_history = _trim_history_segments(
            history_cleaned,
            max_turns=max(1, turns_limit),
            max_chars=max(1, chars_limit),
            current_chars=current_chars,
        )
        return kept_history + current_cleaned

    current_chars = sum(_message_char_len(msg) for msg in current_cleaned)
    kept_history = _trim_history_segments(
        history_cleaned,
        max_turns=max(0, turns_limit),
        max_chars=max(0, chars_limit),
        current_chars=current_chars,
    )
    return kept_history + current_cleaned


def clear_draft_and_retry_state() -> dict[str, None]:
    """统一清空父图的当前草稿与重试状态槽位。"""
    return {"pending_draft": None, "retry_state": None}


def get_pending_draft(
    state: Mapping[str, Any], *kinds: DraftKind
) -> PendingDraft | None:
    """按期望草稿类型读取统一草稿槽位。"""
    draft = state.get("pending_draft")
    if not isinstance(draft, dict):
        return None
    if kinds and draft.get("kind") not in kinds:
        return None
    return draft  # type: ignore[return-value]


def get_retry_state(
    state: Mapping[str, Any], *kinds: RetryKind
) -> RetryState | None:
    """按期望重试类型读取统一重试槽位。"""
    retry = state.get("retry_state")
    if not isinstance(retry, dict):
        return None
    if kinds and retry.get("kind") not in kinds:
        return None
    return retry  # type: ignore[return-value]


def get_retry_count(state: Mapping[str, Any], *kinds: RetryKind) -> int:
    retry = get_retry_state(state, *kinds)
    if retry is None:
        return 0
    return int(retry.get("count") or 0)


def parse_draft_uuid(draft_id: str | None) -> UUID | None:
    """只解析检查点中的草稿标识，重放确认时不能生成新标识。"""
    try:
        return UUID(str(draft_id))
    except (TypeError, ValueError):
        return None


def resolve_thread_uuid(
    runtime: Runtime[InsuranceAgentContext],
    config: RunnableConfig | None,
) -> UUID | None:
    context_thread_id = getattr(runtime.context, "thread_id", None)
    if isinstance(context_thread_id, UUID):
        return context_thread_id
    if isinstance(context_thread_id, str) and context_thread_id.strip():
        try:
            return UUID(context_thread_id.strip())
        except ValueError:
            return None
    configurable = (config or {}).get("configurable", {})
    raw_thread_id = configurable.get("thread_id")
    if isinstance(raw_thread_id, UUID):
        return raw_thread_id
    if isinstance(raw_thread_id, str) and raw_thread_id.strip():
        try:
            return UUID(raw_thread_id.strip())
        except ValueError:
            return None
    return None
