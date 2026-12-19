from contextlib import AsyncExitStack

from langchain.agents import create_agent

from app.agents.advisor_prompts import (
    CONSULTATION_AND_CLAUSE_TOOLS,
    PLAN_LIFECYCLE_TOOLS,
    RECOMMENDATION_AND_PRICING_TOOLS,
    build_advisor_system_prompt,
)
from app.agents.evidence import enforce_evidence
from app.agents.middleware import (
    guard_advisor_tool_rounds,
    load_profile_on_first_turn,
)
from app.agents.schemas import InsuranceAgentContext
from app.core.config import settings
from app.core.llm import build_chat_model, register_client_cleanup
from app.core.logging import get_logger

logger = get_logger(__name__)

ADVISOR_TOOLS = (
    *CONSULTATION_AND_CLAUSE_TOOLS,
    *RECOMMENDATION_AND_PRICING_TOOLS,
    *PLAN_LIFECYCLE_TOOLS,
)
ADVISOR_TOOL_NAMES = frozenset(tool.name for tool in ADVISOR_TOOLS)
SYSTEM_PROMPT = build_advisor_system_prompt()


def init_insurance_advisor(
    *,
    resources: AsyncExitStack | None = None,
    checkpointer: bool | object = False,
):
    """初始化保险顾问 Agent：集成首轮画像预取、单轮工具熔断与分域提示词。"""

    # 1.初始化模型
    model = build_chat_model(settings.llm.advisor_provider)
    register_client_cleanup(model, resources)

    # 2.创建 Agent
    agent = create_agent(
        model=model,
        tools=list(ADVISOR_TOOLS),
        system_prompt=SYSTEM_PROMPT,
        middleware=[load_profile_on_first_turn, guard_advisor_tool_rounds, enforce_evidence],
        checkpointer=checkpointer,
        context_schema=InsuranceAgentContext,  # Context约束
    )
    logger.info("保险顾问Agent初始化成功")
    return agent
