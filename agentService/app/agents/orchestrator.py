"""组装保险顾问父图，所有工作流共享状态、运行上下文和检查点。"""

from contextlib import AsyncExitStack

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import START, StateGraph

from app.agents.schemas import InsuranceAgentContext, InsuranceAgentState
from app.agents.workflows.chitchat import register_chitchat_workflow
from app.agents.workflows.claim import register_claim_workflow
from app.agents.workflows.handoff import register_handoff_workflow
from app.agents.workflows.plan import register_plan_workflow
from app.agents.workflows.routing import register_routing


def init_insurance_orchestrator(
    checkpointer: AsyncPostgresSaver,
    *,
    resources: AsyncExitStack | None = None,
):
    builder = StateGraph(InsuranceAgentState, context_schema=InsuranceAgentContext)
    register_routing(builder, resources=resources)
    register_chitchat_workflow(builder, resources=resources)
    register_plan_workflow(builder, resources=resources)
    register_claim_workflow(builder, resources=resources)
    register_handoff_workflow(builder, resources=resources)

    builder.add_edge(START, "route")
    return builder.compile(checkpointer=checkpointer)
