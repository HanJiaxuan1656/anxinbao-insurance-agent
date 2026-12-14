"""新一轮对话的状态重置、意图分发和固定回复。"""

import re
from contextlib import AsyncExitStack
from typing import Any, Literal

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langgraph.graph import END, StateGraph
from langgraph.types import Command

from app.agents.intent_router import IntentRouter
from app.agents.schemas import InsuranceAgentState, Intent
from app.agents.workflows.claim import clear_claim_state
from app.agents.workflows.handoff import clear_handoff_state
from app.agents.workflows.plan import clear_plan_state

# 只处理一句话中明确要求执行交易的指令。带条件、咨询或否定的表达交给原工作流。
_DIRECT_PURCHASE = re.compile(
    r"(?:请)?(?:我(?:现在)?(?:要|想)|帮我|替我|为我|给我|确认)?(?:立即|直接|现在就)?"
    r"(?:投保|下单|支付|付款|出单)"
    r"(?:(?:刚才|上面|前面|刚刚)?(?:的)?(?:这|那)?(?:个|份|款)?(?:方案|产品|保险|订单))?"
    r"(?:[，,、]?(?:并|再|然后)?(?:帮我|替我)?(?:下单|支付|付款|出单))*[。！!]*"
)


def _is_direct_purchase_request(message: str) -> bool:
    return _DIRECT_PURCHASE.fullmatch(re.sub(r"\s+", "", message)) is not None


async def purchase_guidance_node(state: InsuranceAgentState) -> dict[str, Any]:
    """用固定回复解释能力边界，不推断当前用户已保存、购买或支付。"""
    reply = AIMessage(
        "我不能代你投保、下单、支付或出单。保存方案不等于投保，确认保存不会扣款或让保单生效。\n\n"
        "如果已经保存了方案，可以在「我的方案」里选择产品，点击「去投保」体验模拟流程。"
        "实际投保请通过保险公司官方渠道办理。"
    )
    return {"messages": [reply]}


# 固定说明是父图内部路由，不加入模型能选择的 Intent 枚举。
RouteTarget = Literal[Intent, "purchase_guidance"]


async def route_node(
    state: InsuranceAgentState,
    *,
    router: IntentRouter | None = None,
) -> Command[RouteTarget]:
    """用户发来新消息时清除上一轮草稿，再路由至对应工作流。"""
    previous = state.get("active_workflow", "")
    reset = {
        "previous_workflow": previous,
        **clear_plan_state(),
        **clear_claim_state(),
        **clear_handoff_state(),
    }
    messages = state["messages"]
    current = messages[-1]
    if isinstance(current, HumanMessage) and _is_direct_purchase_request(current.text):
        return Command(
            update={**reset, "active_workflow": "recommendation_plan"},
            goto="purchase_guidance",
        )

    previous_reply = find_previous_ai_message(messages)
    context = f"上轮对话工作流:{previous}\n上轮对话AI回复:{previous_reply}"
    result = await (router or IntentRouter()).route(current.content, context)
    if isinstance(result, str):
        return Command(
            update={
                **reset,
                "active_workflow": "chitchat",
                "messages": [AIMessage(content=result)],
            },
            goto=END,
        )
    return Command(update={**reset, "active_workflow": result.intent}, goto=result.intent)


def find_previous_ai_message(messages: list[BaseMessage]) -> str:
    """查找本轮用户消息之前最近一条可展示的 AI 回复。"""
    for message in reversed(messages[:-1]):
        if isinstance(message, AIMessage) and not message.tool_calls and message.text:
            return message.text
    return ""


def fallback_node(state: InsuranceAgentState) -> dict:
    return {
        "messages": [
            AIMessage(
                "我还不能确定您的需求，请说明是想咨询保险、推荐方案、办理理赔，还是直接输入“转人工”由专员为您服务。"
            )
        ]
    }


def register_routing(
    builder: StateGraph, *, resources: AsyncExitStack | None = None
) -> None:
    router = IntentRouter(resources=resources)

    async def bound_route_node(state: InsuranceAgentState) -> Command[RouteTarget]:
        return await route_node(state, router=router)

    builder.add_node("route", bound_route_node)
    builder.add_node("purchase_guidance", purchase_guidance_node)
    builder.add_node("fallback", fallback_node)
    builder.add_edge("purchase_guidance", END)
    builder.add_edge("fallback", END)
