from contextlib import AsyncExitStack
from typing import Any, Literal
from uuid import uuid4

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from langgraph.runtime import Runtime

from app.agents.intent_router import IntentRouter
from app.agents.insurance_advisor import init_insurance_advisor
from app.agents.tools import emit_additional_info, flatten_plan_items
from app.agents.schemas import (
    InsuranceAgentContext,
    InsuranceAgentState,
    RouteResult,
    Intent
)
from app.agents.chitchat import init_chitchat_agent
from app.infra.database import AsyncSessionFactory
from app.modules.insurance_plan.schemas import InsurancePlanCreate
from app.modules.insurance_plan.service import InsurancePlanService
from app.modules.insurance_plan.exceptions import InvalidPlanProductsError


# 拒绝方案后，模型可能只回一句"我要重新推荐"却不调用工具；
# 最多补推两次明确指令，超过上限就结束，避免无限循环。
MAX_REJECT_RETRY = 2


def _internal_instruction_message(content: str) -> HumanMessage:
    """构造仅用于驱动模型重做的内部提示，不在历史接口和闲聊中展示给用户。"""
    return HumanMessage(
        content=content,
        additional_kwargs={"internal_instruction": True},
    )


# 一、定义节点

# 1.路由节点
async def route_node(
    state: InsuranceAgentState,
    *,
    router: IntentRouter | None = None,
) -> Command[Intent]:
    """意图识别节点，后续再完善"""
    active_router = router or IntentRouter()
    # 1.获取active_workflow，也就是上一轮会话的工作流
    previous_workflow = state.get("active_workflow", "")
    # 2.获取上轮AI消息
    previous_ai_message = find_previous_ai_message(state['messages'])
    # 3.拼接上下文
    context = f"上轮对话工作流:{previous_workflow}\n上轮对话AI回复:{previous_ai_message}"
    # 4.意图识别
    result = await active_router.route(state['messages'][-1].content, context)

    # 4.1.返回str，说明是寒暄，直接返回固定回复，跳至END
    if isinstance(result, str):
        return Command(
            update={
                "messages": [AIMessage(content=result)],
                "previous_workflow": previous_workflow,
                "active_workflow": "chitchat",
                "pending_plan": None,
                "pending_draft_id": None,
                "retry_after_reject": None,
            },
            goto=END,
        )

    # 4.2.返回RouteResult，记录上轮工作流、本轮工作流，并清理上一轮未确认的旧草稿
    return Command(
        update={
            "previous_workflow": previous_workflow,
            "active_workflow": result.intent,
            "pending_plan": None,
            "pending_draft_id": None,
            "retry_after_reject": None,
        },
        goto=result.intent,
    )

def find_previous_ai_message(messages: list[BaseMessage]) -> str:
    """查找本轮用户消息之前最近一条可展示的AI回复"""

    for message in reversed(messages[:-1]):
        # 跳过非AIMessage
        if not isinstance(message, AIMessage):
            continue
        # 跳过工具消息
        if message.tool_calls:
            continue
        # 如果是正常AIMessage，直接返回
        if message.text:
            return message.text
    # 如果是空消息
    return ""


# 2.0 方案草稿入卡前校验：核对产品编号、名称、险种与在售状态，并签发草稿标识
async def validate_plan_node(
    state: InsuranceAgentState,
) -> dict[str, Any] | Command:
    """在展示确认卡之前核对草稿与产品库一致性，避免错配草稿进入用户确认。"""
    pending_plan = state.get("pending_plan")
    if not pending_plan:
        return {"pending_plan": None, "pending_draft_id": None}

    try:
        plan = InsurancePlanCreate.model_validate(pending_plan)
        async with AsyncSessionFactory() as session:
            validated_plan = await InsurancePlanService(session).validate_plan_products(
                plan
            )
    except (InvalidPlanProductsError, ValueError) as error:
        count = state.get("retry_after_reject", 0) or 0
        cleared = {"pending_plan": None, "pending_draft_id": None}
        if count < MAX_REJECT_RETRY:
            return Command(
                update={
                    **cleared,
                    "retry_after_reject": count + 1,
                    "messages": [
                        _internal_instruction_message(
                            f"刚才生成的方案草稿校验未通过（{error}）。"
                            "请重新调用 query_candidate_products 核对产品编号、名称和险种，"
                            "再调用 save_insurance_plan 生成新的方案草稿供我确认。"
                        )
                    ],
                },
                goto="recommendation_plan",
            )
        return Command(
            update={
                **cleared,
                "retry_after_reject": None,
                "messages": [
                    AIMessage(
                        f"方案草稿核对失败：{error}。请告诉我您的需求，我为您重新推荐。"
                    )
                ],
            },
            goto=END,
        )

    return {
        "pending_plan": validated_plan.model_dump(mode="json"),
        "pending_draft_id": str(uuid4()),
    }


# 2.人工确认保险方案节点
async def confirm_plan_node(
    state: InsuranceAgentState,
    runtime: Runtime[InsuranceAgentContext],
) -> dict[str, Any] | Command:
    """把方案草稿交给用户确认；只有 approve 才真正写库。

    中断放在父图独立节点，resume 时只重放本节点，不会无端重跑推荐子图。
    用户拒绝时带着原因跳回推荐节点，让模型按原因重新生成方案并再次确认。
    """
    pending_plan = state.get("pending_plan")
    draft_id = state.get("pending_draft_id")
    user_id = runtime.context.user_id
    if not pending_plan:
        return {"messages": [AIMessage("没有待确认的保险方案。")]}

    decision = interrupt(
        {
            "draft_id": draft_id,
            "plan": pending_plan,
            "confirm_info": "是否确认保存这份保险推荐方案？",
            "action": ["approve", "reject", "discard"],
        }
    )

    # 恢复后清空草稿，避免刷新后再次弹出确认卡片。
    cleared: dict[str, Any] = {"pending_plan": None, "pending_draft_id": None}

    action = decision.get("action") if isinstance(decision, dict) else None

    if action == "discard":
        # 用户明确暂不生成方案：清空草稿并直接结束，不重跑推荐、不再弹确认。
        # retry_after_reject 置 None，避免下一次普通咨询被误判为重做轮次。
        return {
            **cleared,
            "retry_after_reject": None,
            "messages": [AIMessage("已取消本次方案草稿，未保存。")],
        }

    if action != "approve":
        # 用户给出的调整方向是新的修改诉求（例如"再加一个重疾险"）。
        # 跳回推荐节点让模型据此重新生成。这里不能再写入 AIMessage：
        # 若把"下面按这个意见重新推荐"写成助手消息置于消息末尾，模型会
        # 顺势用一句话复述计划而不发起工具调用，ReAct 随即结束，方案丢失。
        # resume 时 ChatService 已把带原因的 HumanMessage 写入历史，足够驱动重做。
        return Command(
            update={**cleared, "retry_after_reject": 0},
            goto="recommendation_plan",
        )

    plan = InsurancePlanCreate.model_validate(pending_plan)
    try:
        async with AsyncSessionFactory() as session:
            service = InsurancePlanService(session)
            plan_id = await service.create_plan(
                user_id=user_id,
                data=plan,
            )
            saved_plan = (
                await service.get_plan(user_id=user_id, plan_id=plan_id)
                if callable(getattr(service, "get_plan", None))
                else None
            )
    except (InvalidPlanProductsError, ValueError) as error:
        count = state.get("retry_after_reject", 0) or 0
        if count < MAX_REJECT_RETRY:
            return Command(
                update={
                    **cleared,
                    "retry_after_reject": count + 1,
                    "messages": [
                        _internal_instruction_message(
                            f"刚才确认的方案校验未通过（{error}）。"
                            "请重新调用 query_candidate_products 查询有效产品，"
                            "再调用 save_insurance_plan 生成新的方案草稿供我确认。"
                        )
                    ],
                },
                goto="recommendation_plan",
            )
        return {
            **cleared,
            "retry_after_reject": None,
            "messages": [
                AIMessage(f"保存方案失败：{error}。请告诉我您的需求，我为您重新推荐。")
            ],
        }

    if saved_plan is not None:
        plan_items = flatten_plan_items([saved_plan])
        if plan_items:
            emit_additional_info({"plan_items": plan_items})

    return {
        **cleared,
        "retry_after_reject": None,
        "messages": [AIMessage(f"保险方案保存成功，方案编号：{plan_id}")],
    }


# 2.1 重做兜底节点：拒绝后模型若只说不做，补一条明确指令逼其调用工具。
async def retry_recommendation_node(state: InsuranceAgentState) -> Command:
    """拒绝方案后的重做轮次里，模型没生成新草稿时再次驱动它调用工具。"""
    count = state.get("retry_after_reject", 0) or 0
    return Command(
        update={
            "retry_after_reject": count + 1,
            "messages": [
                _internal_instruction_message(
                    "请实际调用 query_candidate_products 查询候选产品，"
                    "再调用 save_insurance_plan 生成新的方案草稿供我确认。"
                    "不要只用文字说明你准备怎么做。"
                )
            ],
        },
        goto="recommendation_plan",
    )


def route_after_recommendation(state: InsuranceAgentState) -> str:
    """推荐子图跑完后的去向：有草稿先核验再去确认，重做轮次补推，否则结束。"""
    if state.get("pending_plan"):
        return "validate_plan"
    if state.get("retry_after_reject") is not None:
        count = state.get("retry_after_reject", 0) or 0
        if count < MAX_REJECT_RETRY:
            return "retry_recommendation"
    return END


# 3.理赔节点
async def claim_node(state: InsuranceAgentState) -> dict:
    return {"messages": [AIMessage("理赔工作流暂未接入。")]}


# 5.人工节点
def human_handoff_node(state: InsuranceAgentState) -> dict:
    return {"messages": [AIMessage("已记录转人工请求，后续可接入人工客服系统。")]}


# 6.fallback节点
def fallback_node(state: InsuranceAgentState) -> dict:
    return {"messages": [AIMessage("我还不能确定你的需求，请说明是想咨询保险、推荐方案还是办理理赔。")]}


# 二、定义主Graph
def init_insurance_orchestrator(
    checkpointer: AsyncPostgresSaver,
    *,
    resources: AsyncExitStack | None = None,
):
    """初始化保险顾问主Graph"""
    router = IntentRouter(resources=resources)

    async def bound_route_node(state: InsuranceAgentState) -> Command[Intent]:
        return await route_node(state, router=router)

    builder = StateGraph(InsuranceAgentState, context_schema=InsuranceAgentContext)
    builder.add_node("route", bound_route_node)
    builder.add_node("chitchat", init_chitchat_agent(resources=resources))
    builder.add_node("recommendation_plan", init_insurance_advisor(resources=resources))
    builder.add_node("retry_recommendation", retry_recommendation_node)
    builder.add_node("validate_plan", validate_plan_node)
    builder.add_node("confirm_plan", confirm_plan_node)
    builder.add_node("claim", claim_node)
    builder.add_node("human_handoff", human_handoff_node)
    builder.add_node("fallback", fallback_node)

    builder.add_edge(START, "route")
    builder.add_edge("chitchat", END)
    # 有草稿先经 validate_plan 核对产品一致性后再进入确认；重做轮次没生成草稿则补推工具调用。
    builder.add_conditional_edges(
        "recommendation_plan",
        route_after_recommendation,
        {
            "validate_plan": "validate_plan",
            "retry_recommendation": "retry_recommendation",
            END: END,
        },
    )
    builder.add_edge("validate_plan", "confirm_plan")
    builder.add_edge("confirm_plan", END)
    builder.add_edge("claim", END)
    builder.add_edge("human_handoff", END)
    builder.add_edge("fallback", END)

    return builder.compile(checkpointer=checkpointer)