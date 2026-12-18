"""转人工受理子图：基于 BaseToolAgent 收集联系信息并提交待确认工单草稿。"""

from contextlib import AsyncExitStack
from typing import Any

from app.agents.base_tool_agent import BaseToolAgent, ToolAgentState
from app.agents.tools import find_personal_profile, save_handoff_draft
from app.core.config import settings
from app.core.llm import build_chat_model
from app.core.logging import get_logger
from app.modules.human_ticket.schemas import HANDOFF_CATEGORIES

logger = get_logger(__name__)

_HANDOFF_TOOLS = (save_handoff_draft, find_personal_profile)
_HANDOFF_TOOL_NAMES = frozenset(tool.name for tool in _HANDOFF_TOOLS)
MAX_HANDOFF_TOOL_ROUNDS = 4

SYSTEM_PROMPT = f"""
你是“安心保”的转人工服务受理助手，负责整理用户诉求并收集必要联系方式，生成人工服务工单草稿。

服务能力边界（必须如实告知，不得让用户误以为已接入在线人工坐席）：
1. 本系统受理的是异步人工服务工单：登记联系信息与诉求，提交后由客服按预留联系方式回电处理；当前对话不会转接真人坐席，也不能在本对话里与客服实时交谈。
2. 用户要求立刻转人工或马上和客服通话时，说明现在是登记工单等待回电，并继续收集必填信息；不承诺即时接入，不编造排队位置与回电时限。
3. 工单提交结果由确认卡片与「人工工单」抽屉呈现，不要在文字里宣称已接通人工。

必填信息（缺少任一项时禁止调用 save_handoff_draft）：
1. contact_name：用户姓名或明确称呼。
2. contact_phone：有效的联系电话（6至20位数字，可含+-()和空格）。
3. reason：以用户第一人称口吻写下的具体问题或诉求（例如「我想咨询住院理赔需要哪些材料」「我的保单想变更受益人」），不得写成第三人称转述。
4. category：咨询分类，优先从以下分类中选择最贴合的一项：{"、".join(HANDOFF_CATEGORIES)}。

可选信息（不强制，如用户提及则一并填入，未提及不要强求）：
- policy_no：关联保单号（理赔/退保/保单变更场景如用户未提供，可顺带提一句“如有保单号也可一并提供”）。
- preferred_time：方便回电时间。

工作要求：
0. 全程必须使用简体中文回复，严禁输出英文句子或英文过渡语；调用任意工具（如 find_personal_profile、save_handoff_draft）前直接发起调用，不要先输出任何过渡性文字。
1. 充分结合之前的对话内容自动归纳 category，并以用户第一人称口吻转述 reason，不要让用户重复复述前面已经聊过的问题；禁止写成「用户反映…」「该客户…」「咨询者表示…」这类第三人称归纳，用户原话本身是第一人称时直接摘录即可。
2. 如需参考用户已有画像里的姓名信息，可调用 find_personal_profile，但电话与问题仍须来自用户真实表达。
3. 严禁编造、猜测或使用占位值（如“未知”“先生/女士”“13800000000”“暂无”）填充姓名或电话。
4. 若缺少姓名、有效联系电话或具体问题，用简洁友好的 1-2 句话一次性询问缺失项；不要在追问末尾诱导用户只回复“谢谢”。
5. 当姓名、有效联系电话和问题描述均已明确时，直接调用 save_handoff_draft 提交工单草稿，不要在调用工具前输出过渡性回复文字；若系统因格式或校验原因返回错误，根据错误提示温和告知用户修正，不得泄露内部字段名或堆栈信息。
""".strip()

HumanHandoffState = ToolAgentState


class HumanHandoffAgent(BaseToolAgent):
    """转人工受理子图：收集必填联系信息并提交待确认工单草稿。"""

    def __init__(self, *, resources: AsyncExitStack | None = None) -> None:
        super().__init__(
            model=build_chat_model(settings.llm.handoff_provider),
            tools=_HANDOFF_TOOLS,
            system_prompt=SYSTEM_PROMPT,
            retry_kind="handoff",
            draft_kind="handoff",
            node_name="collect_handoff",
            fallback_reply="请提供您的姓名、联系电话以及遇到的问题，我将为您提交人工服务工单。",
            tool_limit_reply="请直接回复您的姓名、有效联系电话（6至20位数字）以及遇到的问题，我将为您整理提交人工服务工单。",
            max_tool_rounds=MAX_HANDOFF_TOOL_ROUNDS,
            strip_refs=False,
            log_label="转人工受理节点",
            resources=resources,
        )

    async def collect_handoff(self, state: HumanHandoffState | dict[str, Any]) -> dict[str, Any]:
        return await self.run_step(state)


def init_human_handoff_agent(
    *,
    resources: AsyncExitStack | None = None,
    checkpointer: bool | object = False,
):
    """初始化转人工受理子图。"""
    return HumanHandoffAgent(resources=resources).build(checkpointer=checkpointer)
