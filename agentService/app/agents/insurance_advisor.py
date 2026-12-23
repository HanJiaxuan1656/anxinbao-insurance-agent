"""保险顾问子图：基于统一 create_agent 中间件栈装配画像预取、熔断、证据校验与方案护栏。"""

from contextlib import AsyncExitStack

from langchain.agents import create_agent

from app.agents.advisor_prompts import (
    CONSULTATION_AND_CLAUSE_TOOLS,
    PLAN_LIFECYCLE_TOOLS,
    RECOMMENDATION_AND_PRICING_TOOLS,
    build_advisor_system_prompt,
)
from app.agents.clause_fast_path import build_clause_fast_path
from app.agents.middleware import (
    ADVISOR_TOOL_LIMIT_REPLY,
    MAX_ADVISOR_TOOL_ROUNDS,
    build_workflow_agent,
    load_profile_on_first_turn,
)
from app.agents.workflows.plan_guardrails import plan_guardrail_middleware
from app.core.config import settings
from app.core.llm import build_chat_model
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
    """初始化保险顾问子图：集成首轮画像预取、统一横切中间件与方案护栏。"""
    model = build_chat_model(settings.llm.advisor_provider)
    agent = build_workflow_agent(
        model=model,
        tools=ADVISOR_TOOLS,
        system_prompt=SYSTEM_PROMPT,
        max_tool_rounds=MAX_ADVISOR_TOOL_ROUNDS,
        tool_limit_reply=ADVISOR_TOOL_LIMIT_REPLY,
        draft_kinds=("plan", "plan_change"),
        retry_kinds=("plan_rework", "plan_unissued"),
        defer_on_retry_hint=True,
        strip_refs=True,
        log_label="保险顾问节点",
        name_prefix="Advisor",
        before_middleware=(build_clause_fast_path(model), load_profile_on_first_turn),
        after_middleware=(plan_guardrail_middleware,),
        resources=resources,
        checkpointer=checkpointer,
        agent_factory=create_agent,
    )
    logger.info("保险顾问Agent初始化成功")
    return agent
