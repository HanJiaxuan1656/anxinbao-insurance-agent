"""检测推荐回复中缺失的草稿和误导性的投保、支付表述。"""

import re
from collections.abc import Sequence

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage

from app.agents.schemas import InsuranceAgentState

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
