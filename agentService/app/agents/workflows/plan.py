"""保险方案的推荐、校验、确认、重做和保存。"""

from contextlib import AsyncExitStack
from typing import Any, Literal
from uuid import uuid4

from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt

from app.agents.dependencies import get_agent_deps
from app.agents.insurance_advisor import init_insurance_advisor
from app.agents.schemas import InsuranceAgentContext, InsuranceAgentState
from app.agents.workflows.common import (
    clear_draft_and_retry_state,
    get_pending_draft,
    get_retry_count,
    get_retry_state,
    parse_draft_uuid,
    resolve_thread_uuid,
)
from app.agents.workflows.plan_guardrails import (
    MAX_PLAN_RETRIES,
    MAX_UNISSUED_PLAN_RETRIES,
)
from app.modules.insurance_plan.exceptions import (
    InsurancePlanDraftConflictError,
    InsurancePlanNotFoundError,
    InsurancePlanNotDeletableError,
    InvalidPlanProductsError,
)
from app.modules.insurance_plan.schemas import InsurancePlanCreate, PlanChange

__all__ = [
    "MAX_PLAN_RETRIES",
    "MAX_UNISSUED_PLAN_RETRIES",
    "clear_plan_state",
    "confirm_plan_node",
    "register_plan_workflow",
    "retry_recommendation_node",
    "route_after_recommendation",
    "validate_plan_node",
]


def clear_plan_state() -> dict[str, None]:
    return clear_draft_and_retry_state()


async def validate_plan_node(
    state: InsuranceAgentState,
) -> Command[Literal["confirm_plan", "recommendation_plan", "__end__"]]:
    """在展示确认卡之前核对草稿与产品库一致性，避免错配草稿进入用户确认。"""
    draft = get_pending_draft(state, "plan", "plan_change")
    if not draft or not draft.get("payload"):
        return Command(update={"pending_draft": None}, goto=END)

    if draft["kind"] == "plan_change":
        change = PlanChange.model_validate(draft["payload"])
        return Command(
            update={
                "pending_draft": {
                    "kind": "plan_change",
                    "payload": change.model_dump(mode="json"),
                    "draft_id": str(uuid4()),
                },
                "retry_state": None,
            },
            goto="confirm_plan",
        )

    try:
        plan = InsurancePlanCreate.model_validate(draft["payload"])
        deps = get_agent_deps()
        async with deps.session_factory() as session:
            validated_plan = await deps.insurance_plan_service_builder(session).validate_plan_products(
                plan
            )
    except (InvalidPlanProductsError, ValueError) as error:
        cleared = clear_plan_state()
        count = get_retry_count(state, "plan_rework")
        if count < MAX_PLAN_RETRIES:
            return Command(
                update={
                    "pending_draft": None,
                    "retry_state": {
                        "kind": "plan_rework",
                        "count": count + 1,
                        "hint": (
                            f"刚才生成的方案草稿校验未通过（{error}）。"
                            "请保留已知被保人周岁并以 insured_age 重新调用 query_candidate_products，核对年龄、产品编号、名称和险种，"
                            "再调用 save_insurance_plan 生成新的方案草稿供我确认。"
                        ),
                    },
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
            "pending_draft": {
                "kind": "plan",
                "payload": validated_plan.model_dump(mode="json"),
                "draft_id": str(uuid4()),
            },
            "retry_state": None,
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
        deps = get_agent_deps()
        async with deps.session_factory() as session:
            applied = await deps.insurance_plan_service_builder(session).confirm_change(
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
    draft = get_pending_draft(state, "plan", "plan_change")
    pending_plan = draft.get("payload") if draft else None
    draft_id = draft.get("draft_id") if draft else None
    user_id = runtime.context.user_id
    if not draft or not pending_plan:
        return {"messages": [AIMessage("没有待确认的保险方案。")]}

    if draft["kind"] == "plan_change":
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
        return {
            **cleared,
            "messages": [AIMessage("已取消本次方案草稿，未保存。")],
        }

    if action != "approve":
        # 用户给出的调整方向是新的修改诉求（例如"再加一个重疾险"）。
        # 跳回推荐节点让模型据此重新生成。这里不能再写入 AIMessage。
        return Command(
            update={
                "pending_draft": None,
                "retry_state": {"kind": "plan_rework", "count": 0},
            },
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
        deps = get_agent_deps()
        async with deps.session_factory() as session:
            plan_id = await deps.insurance_plan_service_builder(session).create_or_get_plan_from_draft(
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
        count = get_retry_count(state, "plan_rework")
        if count < MAX_PLAN_RETRIES:
            return Command(
                update={
                    "pending_draft": None,
                    "retry_state": {
                        "kind": "plan_rework",
                        "count": count + 1,
                        "hint": (
                            f"刚才确认的方案校验未通过（{error}）。"
                            "请重新调用 query_candidate_products 查询有效产品，"
                            "再调用 save_insurance_plan 生成新的方案草稿供我确认。"
                        ),
                    },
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


async def retry_recommendation_node(
    state: InsuranceAgentState,
) -> Command[Literal["recommendation_plan", "validate_plan", "__end__"]]:
    """复核已排队的重试请求并返回推荐节点，不再写入内部伪用户消息。"""
    if get_pending_draft(state, "plan", "plan_change"):
        return Command(goto="validate_plan")
    retry = get_retry_state(state, "plan_rework", "plan_unissued")
    if retry and retry.get("hint"):
        return Command(goto="recommendation_plan")
    return Command(update=clear_plan_state(), goto=END)


def route_after_recommendation(state: InsuranceAgentState) -> str:
    """推荐子图完成后的去向：有草稿去校验确认，有重试指令进重做节点，否则结束本轮。"""
    if get_pending_draft(state, "plan", "plan_change"):
        return "validate_plan"
    retry = get_retry_state(state, "plan_rework", "plan_unissued")
    if retry and retry.get("hint"):
        return "retry_recommendation"
    return END


def register_plan_workflow(
    builder: StateGraph, *, resources: AsyncExitStack | None = None
) -> None:
    builder.add_node("recommendation_plan", init_insurance_advisor(resources=resources))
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
