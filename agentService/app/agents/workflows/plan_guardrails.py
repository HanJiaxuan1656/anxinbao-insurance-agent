"""检测推荐回复中缺失的草稿和误导性的投保、支付表述，并提供顾问专属后置护栏。"""

import re
from collections.abc import Sequence
from typing import Any
from uuid import uuid4

from langchain.agents.middleware import AgentMiddleware, after_agent
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, RemoveMessage
from langgraph.runtime import Runtime

from app.agents.schemas import (
    InsuranceAgentContext,
    InsuranceAgentState,
    WorkflowAgentState,
)
from app.agents.workflows.common import (
    get_pending_draft,
    get_retry_state,
    last_real_user_index,
)

MAX_PLAN_RETRIES = 2
MAX_UNISSUED_PLAN_RETRIES = 1
_REWORK_RETRY_HINT = (
    "请实际调用 query_candidate_products 查询候选产品，"
    "再调用 save_insurance_plan 生成新的方案草稿供我确认。"
    "不要只用文字说明你准备怎么做。"
)
_UNISSUED_DRAFT_RETRY_HINT = (
    "你刚才在回复中声称已生成方案草稿或请用户在方案卡片确认，"
    "但尚未实际调用 save_insurance_plan，前端没有收到确认卡片。"
    "请立即使用本轮已查询并试算的真实 product_id、product_name、category 和试算保费，"
    "调用 save_insurance_plan 提交方案草稿（若尚缺候选产品信息则先调用 query_candidate_products）；"
    "若用户尚在咨询而非确认生成方案，请直接向用户追问确认，不要再写“已生成方案草稿”或“请在方案卡片确认”。"
)
_PLAN_EXHAUSTED_REPLY = "抱歉，本次未能生成方案草稿，未保存新方案。您可以补充保障需求或稍后重试。"

_PLAN_CLAUSE = re.compile(r"[^。\n！？?!；;]+")
# 这些开场词可以单独占一个流式片段，但不构成可单独保留的说明。
_DRAFT_INTRO = re.compile(r"\s*(?:好的?[，,]?\s*)?(?:我们?)?\s*")
_UNISSUED_PLAN_EXCLUSION_PATTERNS = (
    re.compile(
        r"(?:暂不|未|没有|取消)[^\n。！？?!]{0,10}(?:生成|提交|保存)?[^\n。！？?!]{0,8}方案草稿"
    ),
    re.compile(r"(?:是否|能否|需要我|要我|要不要)[^\n。！？?!]*?(?:生成|整理)[^\n。！？?!]*?方案"),
    re.compile(r"(?:保存方案失败|方案草稿核对失败|校验未通过)"),
)
_UNISSUED_PLAN_CLAIM_PATTERNS = (
    re.compile(
        r"(?:已(?:经|为您|按)?|现已|并据此|据此)[^\n。！？?!]*?(?:生成|提交)[^\n。！？?!]*?方案草稿"
    ),
    re.compile(r"方案草稿(?:已|已经)(?:生成|提交|发送)"),
    re.compile(
        r"(?:请在|请于|在下方)[^\n。！？?!]*?(?:方案卡片|确认卡片|确认卡)[^\n。！？?!]*?确认"
    ),
    re.compile(
        r"(?:已|已经|现已)[^\n。！？?!]*?(?:弹出|展示|提交)[^\n。！？?!]*?(?:方案卡片|确认卡片|确认卡|草稿提交确认)"
    ),
)


def latest_attempt_reply(messages: list[BaseMessage]) -> AIMessage | None:
    """只找这次尝试的回复，内部重试指令也会开始一次新尝试。"""
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            break
        if isinstance(message, AIMessage) and not message.tool_calls and message.text:
            return message
    return None


def claims_unissued_plan_draft(
    state_or_messages: InsuranceAgentState | Sequence[BaseMessage],
) -> bool:
    """检查最后一次回复是否声称已生成草稿或提示在卡片上确认。"""
    messages = (
        list(state_or_messages)
        if isinstance(state_or_messages, Sequence)
        else state_or_messages.get("messages", [])
    )
    reply = latest_attempt_reply(messages)
    return reply is not None and draft_claim_prefix(reply.text) is not None


def draft_claim_prefix(text: str) -> str | None:
    """返回第一条错误草稿声明之前的说明，None 表示没有此类声明。"""
    for part in _PLAN_CLAUSE.finditer(text):
        clause = part.group()
        if any(pattern.search(clause) for pattern in _UNISSUED_PLAN_EXCLUSION_PATTERNS):
            continue
        starts = [
            match.start() for pattern in _UNISSUED_PLAN_CLAIM_PATTERNS
            if (match := pattern.search(clause))
        ]
        if starts:
            offset = min(starts)
            if _DRAFT_INTRO.fullmatch(clause[:offset]):
                offset = 0
            return text[:part.start() + offset]
    return None


# 与上面的草稿声明匹配。句首提示可能跨多个流式片段，例如「请」+「在方案卡片确认」。
_DRAFT_STARTS = ("已", "现已", "据此", "并据此", "方案草稿", "请在", "请于", "在下方")
_DRAFT_PARTIAL_STARTS = tuple({
    word[:size] for word in _DRAFT_STARTS for size in range(1, len(word))
})


def pending_plan_clause(text: str) -> bool:
    """只暂存可能提及确认卡的未完分句，普通咨询仍按片段输出。"""
    tail = re.split(r"[。\n！？?!；;]", text)[-1]
    return bool(tail) and (
        _DRAFT_INTRO.fullmatch(tail) is not None
        or tail.endswith(_DRAFT_PARTIAL_STARTS)
        or any(word in tail for word in _DRAFT_STARTS)
    )


# 草稿处于未投保状态。交易动作及成功声明不能用作方案卡的按钮或操作提示。
_PLAN_TRANSACTION = re.compile(
    r"(?:确认投保(?!人|信息|资料|条件|资格|意向)|提交投保|立即投保|确认支付|立即支付|立即付款|确认付款)"
    r"|(?:投保|支付|付款|扣款|下单|出单)已?成功|保单已生效|(?:已|成功)(?:为您|为你)?(?:完成)?(?:投保|支付|付款|扣款|下单|出单)"
)


_PLAN_NEGATION = re.compile(r"(?:不能|不等于|不代表|不可|不是|并非|不会|无需|不要|请勿|无法|不应|没有)(?:点击|选择|代你|代您)?$")


def _misleading_plan_action(text: str) -> bool:
    compact = re.sub(r"[\s*`“”‘’「」]+", "", text)
    for match in _PLAN_TRANSACTION.finditer(compact):
        prefix = compact[:match.start()]
        if _PLAN_NEGATION.search(prefix):
            continue
        if re.search(r"(?:保险公司|官方)(?:的)?(?:页面|渠道|网站|官网)(?:上)?(?:点击|选择)?$", prefix):
            continue
        return True
    return False


def replace_latest_reply(
    messages: list[BaseMessage], content: str
) -> list[BaseMessage]:
    """在消息写入检查点前替换本轮最新文本回复，避免持久化后再按同 id 覆写。"""
    reply = latest_attempt_reply(messages)
    replacement = AIMessage(content=content)
    if reply is None:
        return [*messages, replacement]
    return [replacement if msg is reply else msg for msg in messages]


def sanitize_plan_messages(
    messages: list[BaseMessage], *, prefix: str = ""
) -> list[BaseMessage]:
    """写入检查点前规范化推荐方案回复：合入保留前缀并拦截误导性交易表述。"""
    reply = latest_attempt_reply(messages)
    if reply is not None and _misleading_plan_action(reply.text):
        return replace_latest_reply(
            messages,
            "请核对方案卡片里的产品和预算。点击「确认保存方案」只会保存这份推荐方案，不会投保、扣款或出单。",
        )
    if reply is None:
        text = "请核对草稿，点击「确认保存方案」仅保存方案，不会投保或扣款。"
        if prefix:
            text = f"{prefix}\n\n{text}"
        return [*messages, AIMessage(content=text)]
    if prefix and not reply.text.startswith(prefix):
        combined = f"{prefix}\n\n{reply.text}" if reply.text else prefix
        return replace_latest_reply(messages, combined)
    return messages


def _replace_reply_updates(
    reply: AIMessage | None,
    new_content: str,
) -> list[BaseMessage]:
    """构造撤回旧回复并写入新回复的增量消息列表，保证历史不残余误导文本。"""
    updates: list[BaseMessage] = []
    if reply is not None and reply.id:
        updates.append(RemoveMessage(id=reply.id))
    updates.append(AIMessage(id=f"lc_run--{uuid4()}", content=new_content))
    return updates


def apply_plan_guardrails(
    state: WorkflowAgentState | dict[str, Any],
    *,
    max_plan_retries: int = MAX_PLAN_RETRIES,
    max_unissued_retries: int = MAX_UNISSUED_PLAN_RETRIES,
) -> dict[str, Any] | None:
    """顾问子图专属收尾护栏：校验草稿文案规范，并在漏调工具或重做未果时撤回失败回复并排队重试。"""
    messages = list(state.get("messages", []))
    idx = last_real_user_index(messages)
    turn_messages = messages[idx:] if idx >= 0 else messages
    reply = latest_attempt_reply(turn_messages)

    incoming_retry = get_retry_state(state, "plan_rework", "plan_unissued")
    previous_prefix = (incoming_retry or {}).get("reply_prefix") or ""
    retry_kind = incoming_retry.get("kind") if incoming_retry else None
    retry_count = int((incoming_retry or {}).get("count") or 0)
    new_draft = get_pending_draft(state, "plan", "plan_change")

    if new_draft is not None:
        next_retry = (
            {"kind": "plan_rework", "count": retry_count}
            if retry_kind == "plan_rework"
            else None
        )
        update: dict[str, Any] = {"retry_state": next_retry}
        if new_draft["kind"] == "plan_change":
            target_text = "请核对变更内容，确认前原方案保持不变。"
            if reply is None or reply.text != target_text:
                update["messages"] = _replace_reply_updates(reply, target_text)
        else:
            sanitized = sanitize_plan_messages(turn_messages, prefix=previous_prefix)
            sanitized_reply = latest_attempt_reply(sanitized)
            if sanitized_reply is not None and (
                reply is None or sanitized_reply.text != reply.text
            ):
                update["messages"] = _replace_reply_updates(reply, sanitized_reply.text)
        return update

    reply_text = reply.text if reply else ""

    def build_exhausted_update(prefix: str) -> dict[str, Any]:
        final_text = f"{prefix}\n\n{_PLAN_EXHAUSTED_REPLY}" if prefix else _PLAN_EXHAUSTED_REPLY
        return {
            "messages": _replace_reply_updates(reply, final_text),
            "pending_draft": None,
            "retry_state": None,
        }

    def build_retry_update(
        kind: str,
        next_count: int,
        hint: str,
        prefix: str,
    ) -> dict[str, Any]:
        updates: list[BaseMessage] = (
            [RemoveMessage(id=reply.id)]
            if reply is not None and reply.id
            else []
        )
        return {
            **({"messages": updates} if updates else {}),
            "pending_draft": None,
            "retry_state": {
                "kind": kind,
                "count": next_count,
                "hint": hint,
                "failed_reply": reply_text or None,
                "reply_prefix": prefix or None,
            },
        }

    if retry_kind == "plan_rework":
        if retry_count < max_plan_retries:
            return build_retry_update(
                "plan_rework", retry_count + 1, _REWORK_RETRY_HINT, previous_prefix
            )
        return build_exhausted_update(previous_prefix)

    claimed_prefix = draft_claim_prefix(reply_text)
    if claimed_prefix is not None:
        effective_prefix = previous_prefix or claimed_prefix
        unissued_count = retry_count if retry_kind == "plan_unissued" else 0
        if unissued_count < max_unissued_retries:
            return build_retry_update(
                "plan_unissued",
                unissued_count + 1,
                _UNISSUED_DRAFT_RETRY_HINT,
                effective_prefix,
            )
        return build_exhausted_update(effective_prefix)

    if previous_prefix:
        if reply_text:
            final_text = (
                reply_text
                if reply_text.startswith(previous_prefix)
                else f"{previous_prefix}\n\n{reply_text}"
            )
            msg_updates = (
                _replace_reply_updates(reply, final_text)
                if final_text != reply_text
                else []
            )
        else:
            msg_updates = [AIMessage(id=f"lc_run--{uuid4()}", content=previous_prefix)]
        return {
            **({"messages": msg_updates} if msg_updates else {}),
            "pending_draft": None,
            "retry_state": None,
        }

    if incoming_retry is not None:
        return {"pending_draft": None, "retry_state": None}
    return None


def build_plan_guardrail_middleware(
    *,
    max_plan_retries: int = MAX_PLAN_RETRIES,
    max_unissued_retries: int = MAX_UNISSUED_PLAN_RETRIES,
    name: str = "PlanGuardrailMiddleware",
) -> AgentMiddleware[WorkflowAgentState, InsuranceAgentContext]:
    """生成绑定在顾问子图收尾阶段的护栏中间件。"""

    @after_agent(state_schema=WorkflowAgentState, name=name)
    async def _guard_plan_turn(
        state: WorkflowAgentState,
        runtime: Runtime[InsuranceAgentContext],
    ) -> dict[str, Any] | None:
        return apply_plan_guardrails(
            state,
            max_plan_retries=max_plan_retries,
            max_unissued_retries=max_unissued_retries,
        )

    return _guard_plan_turn


plan_guardrail_middleware = build_plan_guardrail_middleware()
