"""Load saved personal-profile snapshots before a conversation's first model call."""

import json
from typing import Any, NotRequired
from uuid import uuid4

from fastapi.encoders import jsonable_encoder
from langchain.agents.middleware import AgentState, before_agent
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.runtime import Runtime

from app.agents.schemas import InsuranceAgentContext
from app.agents.contracts import CollaborationState
from app.infra.database import AsyncSessionFactory
from app.modules.insurance_plan.service import InsurancePlanService


class InsuranceAdvisorState(AgentState, CollaborationState):
    personal_profile_checked: NotRequired[bool]
    pending_plan: NotRequired[dict[str, Any] | None]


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

    # Record the completed prerequisite using the same result as the query tool.
    # Add the call/result pair atomically, without leaving an unanswered call
    # in the checkpoint if the database lookup fails.
    call_id = f"profile_lookup_{uuid4().hex}"
    return {
        "personal_profile_checked": True,
        "messages": [
            AIMessage(
                content="",
                tool_calls=[{
                    "name": "find_personal_profile",
                    "args": {},
                    "id": call_id,
                }],
            ),
            ToolMessage(
                content=json.dumps(jsonable_encoder(result), ensure_ascii=False),
                name="find_personal_profile",
                tool_call_id=call_id,
            ),
        ],
    }
