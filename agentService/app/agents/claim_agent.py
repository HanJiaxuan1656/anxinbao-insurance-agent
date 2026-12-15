from contextlib import AsyncExitStack
import re
from typing import Any

from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langgraph.graph import END, START, StateGraph
from langgraph.prebuilt import ToolNode

from app.agents.schemas import InsuranceAgentContext, InsuranceAgentState
from app.agents.tools import (
    list_my_claims,
    list_my_policies,
    query_product_clause,
    save_claim_draft,
)
from app.core.config import settings
from app.core.llm import build_chat_model, register_client_cleanup
from app.core.logging import get_logger

logger = get_logger(__name__)

_CLAIM_TOOL_NAMES = frozenset(
    {
        list_my_policies.name,
        list_my_claims.name,
        query_product_clause.name,
        save_claim_draft.name,
    }
)
MAX_CLAIM_TOOL_ROUNDS = 6
_REF_MARKER_PATTERN = re.compile(r"\[ref-\d+\]", re.IGNORECASE)

SYSTEM_PROMPT = """
你是“安心保”的智能理赔服务助手，负责协助用户查询保单与理赔进度、解答理赔条款与所需材料，以及受理自助理赔报案草稿。

能力与规则：
0. 语言与工具调用规范（严格遵守）：
   - 全程必须使用简体中文回答，严禁输出任何英文句子、英文提示或英文过渡语（如 "I'll check..."、"Let me..."）。
   - 调用任何工具（list_my_policies、list_my_claims、query_product_clause、save_claim_draft）前都直接发起工具调用，不要在工具调用前先输出任何过渡性文字（包括中文或英文的“我先查一下”）。
1. 查询保单与理赔进度：
   - 用户询问“我有哪些保单可以理赔”“理赔进度怎么样”“审核结果是什么”时，必须先调用 list_my_policies 或 list_my_claims 查询真实记录，如实回答保单号、险种状态、案件号、审核状态、核定金额和审核备注；
   - 严禁编造保单号、案件号、审核结论或赔付金额。
2. 解答理赔条款与理赔材料：
   - 回答任何涉及产品条款、保障范围、免责情形、等待期、免赔额、赔付条件或所需材料的问题时，必须先确定对应的 product_id（用户提到已购保单时优先调用 list_my_policies 获取 product_id），再在当前轮次调用 query_product_clause 检索官方条款原文；
   - 每一轮涉及条款的问题都必须在当前轮次重新调用 query_product_clause，即使前文已经查询或讨论过同一产品或同一条款，也严禁跳过检索直接依据上文复述；
   - 回答中的每一处条款事实陈述后必须紧跟本轮检索结果对应的 [ref-xxx] 引用标记，禁止复用历史轮次编号或编造编号；若本轮未调用 query_product_clause，严禁输出任何 [ref-xxx] 标记。
3. 自助提交理赔申请（仅当用户明确表达要发起报案或申请理赔时执行）：
   - 先调用 list_my_policies 核实用户当前有哪些 status="active"（保障中）的有效保单：
     * 对已到期（expired）且有到期时间的保单，可补报保障期内事故。须追问具体出险日期、时间和时区，再填入 incident_at（带偏移量的 ISO 8601 时间），不得猜测。保障中的保单如有明确出险时间也一并填写；
     * 若没有保障中保单或可补报的已到期保单，如实告知用户，不要调用 save_claim_draft；
     * 若用户有多份 active 保单且未明确是哪一份，列出保单名称、保单号与承保公司，用 1-2 句话请用户确认具体保单；
   - 必填信息：有效保单的 policy_id（必须是 list_my_policies 返回的 UUID 格式 id，如 fcc2f34e-c1ec-46dd-bf0c-79e4b5462dd7，严禁填入 POL-... 开头的保单号；若当前轮未拿到该 UUID，调用 save_claim_draft 前先调用一次 list_my_policies），以及出险及理赔说明 description（至少 2 个字，清楚说明出险原因、时间或就诊情况）；
   - 查询理赔进度时分别说明 requested_amount（原申请金额）与 approved_amount（核定金额），缺失的金额不要推断。
   - 可选信息：申请理赔金额 amount（仅在用户明确提及金额时填入，未提及时留空，严禁猜测或编造金额）；
   - 缺失保单选择或出险说明时，用简洁友好的 1-2 句话一次性追问缺失项；
   - 信息齐全时直接调用 save_claim_draft 提交理赔草稿交由用户确认，调用前不要输出过渡性文字；若系统校验返回错误，根据原因温和引导用户修正，不得泄露内部字段名或堆栈信息。
4. 遇到复杂理赔争议、重大案件纠纷或用户明确要求人工协助时，提醒用户可回复“转人工”创建人工客服工单。
""".strip()


class ClaimState(InsuranceAgentState):
    """智能理赔子图状态，复用父图对话消息与理赔草稿字段。"""


def _last_real_user_index(messages: list[BaseMessage]) -> int:
    for index in range(len(messages) - 1, -1, -1):
        msg = messages[index]
        if isinstance(msg, HumanMessage) and not msg.additional_kwargs.get(
            "internal_instruction"
        ):
            return index
    return -1


def _current_turn_tool_rounds(messages: list[BaseMessage]) -> int:
    """统计本轮用户消息之后已发起的理赔工具调用轮次，防止模型死循环重试。"""
    last_user_index = _last_real_user_index(messages)
    scoped = messages[last_user_index:] if last_user_index >= 0 else messages
    return sum(
        1
        for msg in scoped
        if isinstance(msg, AIMessage) and bool(msg.tool_calls)
    )


def _strip_ref_markers(text: str) -> str:
    """移除传给模型的历史文本中的旧引用标记，避免后续轮次直接复用未检索的编号。"""
    return _REF_MARKER_PATTERN.sub("", text).strip()


def _claim_dialogue_messages(messages: list[BaseMessage]) -> list[BaseMessage]:
    """清洗历史消息：历史轮次仅保留纯文本对话（剔除旧引用角标），当前轮保留理赔工具链与内部纠偏指令。"""
    last_user_index = _last_real_user_index(messages)

    cleaned: list[BaseMessage] = []
    allowed_call_ids: set[str] = set()

    for index, message in enumerate(messages):
        in_current_turn = last_user_index >= 0 and index >= last_user_index
        if not in_current_turn:
            if (
                isinstance(message, HumanMessage)
                and not message.additional_kwargs.get("internal_instruction")
            ):
                cleaned.append(message)
            elif (
                isinstance(message, AIMessage)
                and not message.tool_calls
                and message.text
            ):
                stripped = _strip_ref_markers(message.text)
                if stripped:
                    cleaned.append(AIMessage(content=stripped))
            continue

        if isinstance(message, HumanMessage):
            cleaned.append(message)
        elif isinstance(message, AIMessage):
            if message.tool_calls:
                valid_calls = [
                    call
                    for call in message.tool_calls
                    if call.get("name") in _CLAIM_TOOL_NAMES
                ]
                if not valid_calls:
                    continue
                for call in valid_calls:
                    call_id = call.get("id")
                    if call_id:
                        allowed_call_ids.add(str(call_id))
                cleaned.append(
                    AIMessage(content="", tool_calls=valid_calls)
                )
            elif message.text:
                cleaned.append(message)
        elif isinstance(message, ToolMessage):
            if message.tool_call_id and str(message.tool_call_id) in allowed_call_ids:
                cleaned.append(message)

    return cleaned


class ClaimAgent:
    """智能理赔子图：支持保单/理赔查询、条款引用问答与自助报案草稿收集。"""

    def __init__(self, *, resources: AsyncExitStack | None = None) -> None:
        self.model = build_chat_model(settings.llm.claim_provider)
        register_client_cleanup(self.model, resources)
        self.tools = [
            list_my_policies,
            list_my_claims,
            query_product_clause,
            save_claim_draft,
        ]
        self.model_with_tools = self.model.bind_tools(self.tools)

    async def handle_claim(self, state: ClaimState) -> dict[str, Any]:
        raw_messages = state.get("messages", [])
        if _current_turn_tool_rounds(raw_messages) >= MAX_CLAIM_TOOL_ROUNDS:
            logger.warning(
                "理赔子图工具调用达到单轮上限，停止继续重试",
                max_rounds=MAX_CLAIM_TOOL_ROUNDS,
            )
            return {
                "messages": [
                    AIMessage(
                        content="请直接说明您需要理赔的保单与出险情况（也可补充申请金额），或前往个人中心「理赔记录」发起理赔。"
                    )
                ]
            }

        dialogue = _claim_dialogue_messages(raw_messages)
        merged: AIMessageChunk | None = None
        async for chunk in self.model_with_tools.astream(
            [SystemMessage(content=SYSTEM_PROMPT), *dialogue]
        ):
            merged = chunk if merged is None else merged + chunk

        if merged is None:
            response = AIMessage(
                content="请告诉我您想查询理赔进度、咨询理赔材料，还是为哪份保单发起理赔申请？"
            )
        else:
            tool_calls = list(getattr(merged, "tool_calls", None) or [])
            # 带工具调用的中间消息不保留模型前置过渡语，避免英文/冗余话术污染后续轮次上下文
            text = "" if tool_calls else merged.text
            if not text and not tool_calls:
                text = "请告诉我您想查询理赔进度、咨询理赔材料，还是为哪份保单发起理赔申请？"
            response = AIMessage(
                content=text,
                tool_calls=tool_calls,
                additional_kwargs=dict(getattr(merged, "additional_kwargs", None) or {}),
                response_metadata=dict(getattr(merged, "response_metadata", None) or {}),
            )

        logger.info(
            "智能理赔节点响应完成",
            has_tool_calls=bool(response.tool_calls),
        )
        return {"messages": [response]}

    def build(self):
        builder = StateGraph(ClaimState, context_schema=InsuranceAgentContext)
        builder.add_node("handle_claim", self.handle_claim)
        builder.add_node("tools", ToolNode(self.tools))
        builder.add_edge(START, "handle_claim")
        builder.add_conditional_edges(
            "handle_claim",
            _route_after_model,
            {"tools": "tools", END: END},
        )
        builder.add_conditional_edges(
            "tools",
            _route_after_tools,
            {"handle_claim": "handle_claim", END: END},
        )
        return builder.compile(checkpointer=True)


def _route_after_model(state: ClaimState) -> str:
    messages = state.get("messages", [])
    if messages and isinstance(messages[-1], AIMessage) and messages[-1].tool_calls:
        return "tools"
    return END


def _route_after_tools(state: ClaimState) -> str:
    if state.get("pending_claim"):
        return END
    return "handle_claim"


def init_claim_agent(*, resources: AsyncExitStack | None = None):
    """初始化智能理赔子图。"""
    return ClaimAgent(resources=resources).build()
