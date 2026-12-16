"""保险方案的推荐、校验、确认、重做和保存。"""

from contextlib import AsyncExitStack
from typing import Any, Literal
from uuid import uuid4

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.runnables.base import coerce_to_runnable
from langgraph.graph import END, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt

from app.agents.insurance_advisor import init_insurance_advisor
from app.agents.schemas import InsuranceAgentContext, InsuranceAgentState
from app.agents.workflows.common import (
    internal_instruction_message,
    parse_draft_uuid,
    resolve_thread_uuid,
)
from app.agents.workflows.plan_guardrails import (
    claims_unissued_plan_draft,
    draft_claim_prefix,
    latest_attempt_reply,
    plan_message_update,
)
from app.infra.database import AsyncSessionFactory
from app.modules.insurance_plan.exceptions import (
    InsurancePlanDraftConflictError,
    InsurancePlanNotFoundError,
    InsurancePlanNotDeletableError,
    InvalidPlanProductsError,
)
from app.modules.insurance_plan.schemas import InsurancePlanCreate, PlanChange
from app.modules.insurance_plan.service import InsurancePlanService

# 拒绝后重做与产品校验失败共用方案重试计数，普通轮次漏调工具单独计数。
MAX_PLAN_RETRIES = 2
MAX_UNISSUED_PLAN_RETRIES = 1


def _clear_plan_draft() -> dict[str, None]:
    return {"pending_plan": None, "pending_draft_id": None}


def clear_plan_state() -> dict[str, None]:
    return {
        **_clear_plan_draft(),
        "retry_after_reject": None,
        "retry_unissued_plan_count": None,
    }


async def validate_plan_node(
    state: InsuranceAgentState,
) -> Command[Literal["confirm_plan", "recommendation_plan", "__end__"]]:
    """在展示确认卡之前核对草稿与产品库一致性，避免错配草稿进入用户确认。"""
    pending_plan = state.get("pending_plan")
    if not pending_plan:
        return Command(update=_clear_plan_draft(), goto=END)

    if pending_plan.get("operation") in ("delete", "update"):
        change = PlanChange.model_validate(pending_plan)
        # 变更工具已从当前用户资产中选定目标。确认前统一展示未执行状态。
        notice = "请核对变更内容，确认前原方案保持不变。"
        reply = latest_attempt_reply(state.get("messages", []))
        return Command(update={
            "messages": [AIMessage(id=reply.id if reply else None, content=notice)],
            "pending_plan": change.model_dump(mode="json"),
            "pending_draft_id": str(uuid4()),
        }, goto="confirm_plan")

    try:
        plan = InsurancePlanCreate.model_validate(pending_plan)
        async with AsyncSessionFactory() as session:
            validated_plan = await InsurancePlanService(session).validate_plan_products(
                plan
            )
    except (InvalidPlanProductsError, ValueError) as error:
        cleared = clear_plan_state()
        count = state.get("retry_after_reject", 0) or 0
        if count < MAX_PLAN_RETRIES:
            return Command(
                update={
                    **cleared,
                    "retry_after_reject": count + 1,
                    "messages": [
                        internal_instruction_message(
                            f"刚才生成的方案草稿校验未通过（{error}）。"
                            "请保留已知被保人周岁并以 insured_age 重新调用 query_candidate_products，核对年龄、产品编号、名称和险种，"
                            "再调用 save_insurance_plan 生成新的方案草稿供我确认。"
                        )
                    ],
                },
                goto="recommendation_plan",
            )
        return Command(
            update={
                **cleared,
                "messages": [
                    AIMessage(
                        f"方案草稿核对失败：{error}。请告诉我您的需求，我为您重新推荐。"
                    )
                ],
            },
            goto=END,
        )

    return Command(
        update={
            **plan_message_update(state.get("messages", [])),
            "pending_plan": validated_plan.model_dump(mode="json"),
            "pending_draft_id": str(uuid4()),
            "retry_unissued_plan_count": None,
        },
        goto="confirm_plan",
    )


async def _confirm_change(
    change: PlanChange, draft_id: str | None,
    runtime: Runtime[InsuranceAgentContext], config: RunnableConfig | None,
) -> dict[str, Any]:
    deleting = change.operation == "delete"
    title = f"确认删除以下 {len(change.targets)} 份方案？删除后无法撤销。" if deleting else "确认用新版内容更新原方案？"
    decision = interrupt({
        "interrupt_type": "plan_confirm", "draft_id": draft_id, "confirm_info": title,
        "plan": change.replacement.model_dump(mode="json") if change.replacement else {},
        "change": change.model_dump(mode="json", exclude={"replacement"}),
        "action": ["approve", "discard"],
    })

    def finish(message: str) -> dict:
        return {**clear_plan_state(), "messages": [AIMessage(content=message)]}

    if not isinstance(decision, dict) or decision.get("action") != "approve":
        return finish("已取消本次操作，原方案保持不变。")
    thread_id = resolve_thread_uuid(runtime, config)
    key = parse_draft_uuid(draft_id)
    if (thread_id is None or key is None or decision.get("operation") != change.operation
            or decision.get("draft_id") != str(key)):
        return finish("确认信息与当前操作不匹配，未执行变更，请刷新后重试。")
    try:
        async with AsyncSessionFactory() as session:
            applied = await InsurancePlanService(session).confirm_change(
                runtime.context.user_id, thread_id, key, change
            )
    except (InsurancePlanNotDeletableError, InsurancePlanDraftConflictError, InvalidPlanProductsError):
        return finish("方案、投保状态或产品条件已变化，本次操作未执行，请重新查询并核对。")
    if not applied:
        return finish("该操作已处理过，本次没有重复执行。")
    if deleting:
        return finish(f"已删除 {len(change.targets)} 份未投保方案，跳过 {change.protected_count} 份受保护方案。")
    return finish(f"已更新保险方案，方案编号：{change.targets[0].id}。未下单或扣款。")


async def confirm_plan_node(
    state: InsuranceAgentState,
    runtime: Runtime[InsuranceAgentContext],
    config: RunnableConfig | None = None,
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

    if pending_plan.get("operation") in ("update", "delete"):
        return await _confirm_change(PlanChange.model_validate(pending_plan), draft_id, runtime, config)

    decision = interrupt(
        {
            "interrupt_type": "plan_confirm",
            "draft_id": draft_id,
            "plan": pending_plan,
            "confirm_info": "是否确认保存这份推荐方案？保存后仍为未投保状态，不会扣款或出单。",
            "action": ["approve", "reject", "discard"],
        }
    )

    # 恢复后清空草稿，避免刷新后再次弹出确认卡片。
    cleared = clear_plan_state()

    action = decision.get("action") if isinstance(decision, dict) else None

    if action == "discard":
        # 用户明确暂不生成方案：清空草稿并直接结束，不重跑推荐、不再弹确认。
        # retry_after_reject 置 None，避免下一次普通咨询被误判为重做轮次。
        return {
            **cleared,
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

    thread_id = resolve_thread_uuid(runtime, config)
    draft_uuid = parse_draft_uuid(draft_id)
    if thread_id is None or draft_uuid is None:
        return {
            **cleared,
            "messages": [AIMessage("当前方案草稿标识异常，未保存。请重新生成方案后再确认。")],
        }

    try:
        plan = InsurancePlanCreate.model_validate(pending_plan)
        async with AsyncSessionFactory() as session:
            plan_id = await InsurancePlanService(session).create_or_get_plan_from_draft(
                user_id=user_id,
                thread_id=thread_id,
                draft_id=draft_uuid,
                data=plan,
            )
    except InsurancePlanDraftConflictError:
        return {
            **cleared,
            "messages": [AIMessage("该草稿与当前用户不匹配，请重新生成方案后再确认。")],
        }
    except InsurancePlanNotFoundError:
        return {
            **cleared,
            "messages": [AIMessage("这份草稿对应的方案已删除。如需再次保存，请重新生成方案。")],
        }
    except (InvalidPlanProductsError, ValueError) as error:
        count = state.get("retry_after_reject", 0) or 0
        if count < MAX_PLAN_RETRIES:
            return Command(
                update={
                    **cleared,
                    "retry_after_reject": count + 1,
                    "messages": [
                        internal_instruction_message(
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
            "messages": [
                AIMessage(f"保存方案失败：{error}。请告诉我您的需求，我为您重新推荐。")
            ],
        }

    return {
        **cleared,
        "messages": [AIMessage(f"保险方案保存成功，方案编号：{plan_id}\n方案保存时为未投保状态，本次保存没有下单或扣款。")],
    }


def _retry_limit_reached(state: InsuranceAgentState) -> bool:
    """重做计数从 0 开始，只有 None 表示普通推荐。两个上限互斥。"""
    rework_count = state.get("retry_after_reject")
    if rework_count is not None:
        return rework_count >= MAX_PLAN_RETRIES
    return (state.get("retry_unissued_plan_count") or 0) >= MAX_UNISSUED_PLAN_RETRIES


def _retry_instruction(state: InsuranceAgentState, content: str) -> list[BaseMessage]:
    """模型仍能看到上次尝试的上下文，聊天记录只展示最终答复。"""
    instruction = internal_instruction_message(content)
    reply = latest_attempt_reply(state.get("messages", []))
    if reply is None or not reply.id:
        return [instruction]
    # 按原 id 把这次尝试标为内部消息。普通推荐中已展示的说明仍归入最终回复。
    if state.get("retry_after_reject") is None:
        prefix = draft_claim_prefix(reply.text)
        if prefix:
            instruction.additional_kwargs["plan_reply_prefix"] = prefix
    superseded = reply.model_copy(update={
        "additional_kwargs": {**reply.additional_kwargs, "internal_instruction": True},
    })
    return [superseded, instruction]


async def retry_recommendation_node(state: InsuranceAgentState) -> Command:
    """在调用推荐子图前复核旧检查点中已经排队的重试。"""
    if state.get("pending_plan"):
        return Command(goto="validate_plan")
    if _retry_limit_reached(state):
        reply = latest_attempt_reply(state.get("messages", []))
        update = _finish_plan_attempt(state, {"messages": [reply] if reply else []})
        return Command(update=update, goto=END)

    rejection_count = state.get("retry_after_reject")
    if rejection_count is not None:
        count_update = {"retry_after_reject": rejection_count + 1}
        instruction = (
            "请实际调用 query_candidate_products 查询候选产品，"
            "再调用 save_insurance_plan 生成新的方案草稿供我确认。"
            "不要只用文字说明你准备怎么做。"
        )
    else:
        count_update = {"retry_unissued_plan_count": (state.get("retry_unissued_plan_count") or 0) + 1}
        instruction = (
            "你刚才在回复中声称已生成方案草稿或请用户在方案卡片确认，"
            "但尚未实际调用 save_insurance_plan，前端没有收到确认卡片。"
            "请立即使用本轮已查询并试算的真实 product_id、product_name、category 和试算保费，"
            "调用 save_insurance_plan 提交方案草稿（若尚缺候选产品信息则先调用 query_candidate_products）；"
            "若用户尚在咨询而非确认生成方案，请直接向用户追问确认，不要再写“已生成方案草稿”或“请在方案卡片确认”。"
        )
    return Command(
        update={**count_update, "messages": _retry_instruction(state, instruction)},
        goto="recommendation_plan",
    )


def route_after_recommendation(state: InsuranceAgentState) -> str:
    """推荐子图完成后的去向，拒绝重做与普通补推各自受独立上限控制。"""
    if state.get("pending_plan"):
        return "validate_plan"

    if _retry_limit_reached(state):
        return END
    if state.get("retry_after_reject") is not None or claims_unissued_plan_draft(state):
        return "retry_recommendation"
    return END


def _finish_plan_attempt(state: InsuranceAgentState, result: dict[str, Any]) -> dict[str, Any]:
    """在推荐节点返回前校正最终答复，条件边只负责选择去向。"""
    exhausted = _retry_limit_reached(state) and not result.get("pending_plan")
    prefix = ""
    if state.get("retry_unissued_plan_count") and state.get("messages"):
        instruction = state["messages"][-1]
        if isinstance(instruction, HumanMessage) and instruction.additional_kwargs.get("internal_instruction"):
            prefix = instruction.additional_kwargs.get("plan_reply_prefix", "")
    if not prefix and not exhausted:
        return result

    messages = result.get("messages", [])
    reply = latest_attempt_reply(messages)
    text = reply.text if reply else ""
    if exhausted:
        # 普通补推后若模型改为追问，保留问题。仅在依旧失败时替换回复。
        if state.get("retry_after_reject") is not None or not text or draft_claim_prefix(text) is not None:
            text = "抱歉，本次未能生成方案草稿，未保存新方案。您可以补充保障需求或稍后重试。"
        result = {**result, **clear_plan_state()}
    if prefix and text and not text.startswith(prefix):
        text = prefix + "\n\n" + text
    if not text or (reply and reply.text == text):
        return result
    if reply is None:
        return {**result, "messages": [*messages, AIMessage(content=text)]}
    corrected = AIMessage(id=reply.id, content=text)
    return {**result, "messages": [corrected if msg is reply else msg for msg in messages]}


def register_plan_workflow(
    builder: StateGraph, *, resources: AsyncExitStack | None = None
) -> None:
    advisor = coerce_to_runnable(init_insurance_advisor(resources=resources))

    async def recommend(state: InsuranceAgentState, config: RunnableConfig) -> dict[str, Any]:
        result = await advisor.ainvoke(state, config)
        return _finish_plan_attempt(state, result)

    builder.add_node("recommendation_plan", recommend)
    builder.add_node("retry_recommendation", retry_recommendation_node)
    builder.add_node("validate_plan", validate_plan_node)
    builder.add_node("confirm_plan", confirm_plan_node)
    builder.add_conditional_edges(
        "recommendation_plan",
        route_after_recommendation,
        {
            "validate_plan": "validate_plan",
            "retry_recommendation": "retry_recommendation",
            END: END,
        },
    )
    builder.add_edge("confirm_plan", END)
