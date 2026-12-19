"""智能理赔子图：基于 BaseToolAgent 提供保单/理赔查询、条款引用与自助报案草稿收集。"""

from contextlib import AsyncExitStack
from typing import Any

from app.agents.base_tool_agent import BaseToolAgent, ToolAgentState
from app.agents.tools import (
    list_my_claims,
    list_my_policies,
    query_product_clause,
    save_claim_draft,
)
from app.core.config import settings
from app.core.llm import build_chat_model
from app.core.logging import get_logger

logger = get_logger(__name__)

_CLAIM_TOOLS = (
    list_my_policies,
    list_my_claims,
    query_product_clause,
    save_claim_draft,
)
_CLAIM_TOOL_NAMES = frozenset(tool.name for tool in _CLAIM_TOOLS)
MAX_CLAIM_TOOL_ROUNDS = 6

SYSTEM_PROMPT = """
你是“安心保”的智能理赔服务助手，负责协助用户查询保单与理赔进度、解答理赔条款与所需材料，以及受理自助理赔报案草稿。

能力与规则：
0. 语言与工具调用规范（严格遵守）：
   - 全程必须使用简体中文回答，严禁输出任何英文句子、英文提示或英文过渡语（如 "I'll check..."、"Let me..."）。
   - 调用任何工具（list_my_policies、list_my_claims、query_product_clause、save_claim_draft）前都直接发起工具调用，不要在工具调用前先输出任何过渡性文字（包括中文或英文的“我先查一下”）。
1. 查询保单与理赔进度：
   - 列表工具仅返回一页，has_more 为真时可传下一页 page 继续查询，不可把单页当成全部保单或案件。需要审核备注时传 claim_id 查询详情。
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

ClaimState = ToolAgentState


class ClaimAgent(BaseToolAgent):
    """智能理赔子图：支持保单/理赔查询、条款引用问答与自助报案草稿收集。"""

    def __init__(self, *, resources: AsyncExitStack | None = None) -> None:
        super().__init__(
            model=build_chat_model(settings.llm.claim_provider),
            tools=_CLAIM_TOOLS,
            system_prompt=SYSTEM_PROMPT,
            retry_kind="claim",
            draft_kind="claim",
            node_name="handle_claim",
            fallback_reply="请告诉我您想查询理赔进度、咨询理赔材料，还是为哪份保单发起理赔申请？",
            tool_limit_reply="请直接说明您需要理赔的保单与出险情况（也可补充申请金额），或前往个人中心「理赔记录」发起理赔。",
            max_tool_rounds=MAX_CLAIM_TOOL_ROUNDS,
            strip_refs=True,
            log_label="智能理赔节点",
            resources=resources,
        )

    async def handle_claim(self, state: ClaimState | dict[str, Any]) -> dict[str, Any]:
        return await self.run_step(state)


def init_claim_agent(
    *,
    resources: AsyncExitStack | None = None,
    checkpointer: bool | object = False,
):
    """初始化智能理赔子图。"""
    return ClaimAgent(resources=resources).build(checkpointer=checkpointer)
