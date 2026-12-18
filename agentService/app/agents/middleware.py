"""Load saved personal-profile snapshots before a conversation's first model call."""

import json
from typing import Any, NotRequired
from uuid import uuid4

from fastapi.encoders import jsonable_encoder
from langchain.agents.middleware import AgentState, before_agent, before_model
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.runtime import Runtime

from app.agents.schemas import InsuranceAgentContext, PendingDraft, RetryState
from app.agents.workflows.common import current_turn_tool_rounds
from app.core.logging import get_logger
from app.infra.database import AsyncSessionFactory
from app.modules.insurance_plan.service import InsurancePlanService

logger = get_logger(__name__)
MAX_ADVISOR_TOOL_ROUNDS = 10


class InsuranceAdvisorState(AgentState):
    personal_profile_checked: NotRequired[bool]
    pending_draft: NotRequired[PendingDraft | None]
    retry_state: NotRequired[RetryState | None]


@before_agent(state_schema=InsuranceAdvisorState)
async def load_profile_on_first_turn(
    state: InsuranceAdvisorState,
    runtime: Runtime[InsuranceAgentContext],
) -> dict[str, Any] | None:
    """Perform one successful lookup per checkpointed conversation.

    The result and marker enter state together, so a failed lookup is retried
    rather than being mistaken for an empty profile. No session stays open
    while the model is running.
    """
    if state.get("personal_profile_checked", False):
        return None

    async with AsyncSessionFactory() as session:
        result = await InsurancePlanService(session).find_personal_profile(
            user_id=runtime.context.user_id
        )

    call_id = f"profile_lookup_{uuid4().hex}"
    return {
        "personal_profile_checked": True,
        "messages": [
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "find_personal_profile",
                        "args": {},
                        "id": call_id,
                    }
                ],
            ),
            ToolMessage(
                content=json.dumps(jsonable_encoder(result), ensure_ascii=False),
                name="find_personal_profile",
                tool_call_id=call_id,
            ),
        ],
    }


@before_model(can_jump_to=["end"], state_schema=InsuranceAdvisorState)
async def guard_advisor_tool_rounds(
    state: InsuranceAdvisorState,
    runtime: Runtime[InsuranceAgentContext],
) -> dict[str, Any] | None:
    """为保险顾问 ReAct 循环提供单轮工具调用上限熔断，防止无限重复调用。"""
    if current_turn_tool_rounds(state.get("messages", [])) < MAX_ADVISOR_TOOL_ROUNDS:
        return None
    logger.warning(
        "保险顾问工具调用达到单轮上限，停止继续调工具",
        max_rounds=MAX_ADVISOR_TOOL_ROUNDS,
    )
    return {
        "messages": [
            AIMessage(
                id=f"lc_run--{uuid4()}",
                content="本次咨询检索步骤已达上限，为避免重复查询已暂停继续检索。请补充更具体的产品名称、年龄或保障需求后再继续提问。",
            )
        ],
        "jump_to": "end",
    }
