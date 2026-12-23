"""理赔申请的收集、保单核验、可编辑确认和提交。"""

from contextlib import AsyncExitStack
from typing import Any, Literal
from uuid import uuid4

from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt
from pydantic import ValidationError

from app.agents.claim_agent import init_claim_agent
from app.agents.dependencies import get_agent_deps
from app.agents.schemas import InsuranceAgentContext, InsuranceAgentState
from app.agents.workflows.common import (
    clear_draft_and_retry_state,
    get_pending_draft,
    get_retry_count,
    parse_draft_uuid,
    resolve_thread_uuid,
)
from app.modules.claim import (
    CLAIM_STATUS_LABELS,
    ClaimConflictError,
    ClaimCreate,
    ClaimRequestConflictError,
    PolicyNotClaimableError,
    format_claim_validation_error,
    merge_claim_payload,
)
from app.modules.policy.service import PolicyNotFoundError

MAX_CLAIM_RETRIES = 2


def clear_claim_state() -> dict[str, None]:
    return clear_draft_and_retry_state()


async def validate_claim_node(
    state: InsuranceAgentState,
    runtime: Runtime[InsuranceAgentContext],
) -> Command[Literal["confirm_claim", "claim", "__end__"]]:
    """在展示理赔确认卡前核验保单归属、保障状态与字段合法性，并签发草稿标识。"""
    draft = get_pending_draft(state, "claim")
    pending_claim = draft.get("payload") if draft else None
    if not pending_claim:
        return Command(update={"pending_draft": None}, goto=END)

    user_id = runtime.context.user_id
    detail: str | None = None
    validated_draft = None
    try:
        claim_data = ClaimCreate.model_validate(pending_claim)
        deps = get_agent_deps()
        async with deps.session_factory() as session:
            validated_draft = await deps.claim_service_builder(session).validate_claim_draft(
                user_id=user_id,
                data=claim_data,
            )
    except ValidationError as error:
        detail = format_claim_validation_error(error)
    except (PolicyNotFoundError, PolicyNotClaimableError) as error:
        detail = error.message

    if detail is not None or validated_draft is None:
        cleared = clear_claim_state()
        count = get_retry_count(state, "claim")
        if count < MAX_CLAIM_RETRIES:
            return Command(
                update={
                    "pending_draft": None,
                    "retry_state": {
                        "kind": "claim",
                        "count": count + 1,
                        "hint": (
                            f"刚才生成的理赔申请草稿校验未通过（{detail}）。"
                            "请先调用 list_my_policies 核对用户的保单列表与保障起止时间，"
                            "温和引导用户确认有效保单并补充清晰的出险说明，不要编造保单或内部报错。"
                        ),
                    },
                },
                goto="claim",
            )
        return Command(
            update={
                **cleared,
                "messages": [
                    AIMessage(
                        f"暂未生成理赔申请草稿：{detail}。请确认需要理赔的有效保单及出险说明后重试。"
                    )
                ],
            },
            goto=END,
        )

    return Command(
        update={
            "pending_draft": {
                "kind": "claim",
                "payload": validated_draft.model_dump(mode="json"),
                "draft_id": str(uuid4()),
            },
            "retry_state": None,
        },
        goto="confirm_claim",
    )


async def confirm_claim_node(
    state: InsuranceAgentState,
    runtime: Runtime[InsuranceAgentContext],
    config: RunnableConfig | None = None,
) -> dict[str, Any] | Command:
    """展示理赔确认卡片并支持卡片内编辑后幂等落库。"""
    draft = get_pending_draft(state, "claim")
    pending_claim = draft.get("payload") if draft else None
    draft_id = draft.get("draft_id") if draft else None
    user_id = runtime.context.user_id
    if not pending_claim:
        return {"messages": [AIMessage("没有待确认的理赔申请。")]}

    decision = interrupt(
        {
            "interrupt_type": "claim_confirm",
            "draft_id": draft_id,
            "claim": pending_claim,
            "confirm_info": "请确认或补充理赔申请信息，提交后将进入理赔审核流程。",
            "action": ["approve", "discard"],
        }
    )

    cleared = clear_claim_state()
    action = decision.get("action") if isinstance(decision, dict) else None

    if action == "discard":
        return {
            **cleared,
            "messages": [
                AIMessage("已取消本次理赔申请草稿，未提交。如需继续办理可随时告诉我。")
            ],
        }

    if action != "approve":
        return Command(
            update=cleared,
            goto="claim",
        )

    override = decision.get("payload") if isinstance(decision, dict) else None
    try:
        claim_data = merge_claim_payload(
            pending_claim,
            override if isinstance(override, dict) else None,
        )
    except ValidationError as error:
        detail = format_claim_validation_error(error)
        count = get_retry_count(state, "claim")
        if count < MAX_CLAIM_RETRIES:
            return Command(
                update={
                    "pending_draft": None,
                    "retry_state": {
                        "kind": "claim",
                        "count": count + 1,
                        "hint": (
                            f"提交的理赔信息未通过校验（{detail}）。请提示用户补充或修正后重新调用 save_claim_draft。"
                        ),
                    },
                },
                goto="claim",
            )
        return {
            **cleared,
            "messages": [
                AIMessage(f"提交理赔申请失败（{detail}）。请重新提供完整信息后再试。")
            ],
        }

    resolved_thread_id = resolve_thread_uuid(runtime, config)
    draft_uuid = parse_draft_uuid(draft_id)

    if resolved_thread_id is None or draft_uuid is None:
        return {
            **cleared,
            "messages": [
                AIMessage("当前理赔草稿标识异常，请重新说明理赔需求后再试一次。")
            ],
        }

    try:
        deps = get_agent_deps()
        async with deps.session_factory() as session:
            created = await deps.claim_service_builder(session).create_or_get_claim_from_draft(
                user_id=user_id,
                thread_id=resolved_thread_id,
                draft_id=draft_uuid,
                data=claim_data,
            )
    except ClaimRequestConflictError as error:
        return {**cleared, "messages": [AIMessage(error.message)]}
    except ClaimConflictError:
        return {
            **cleared,
            "messages": [
                AIMessage("该理赔草稿已关联其他会话记录，请重新发起理赔申请。")
            ],
        }
    except (PolicyNotFoundError, PolicyNotClaimableError) as error:
        count = get_retry_count(state, "claim")
        if count < MAX_CLAIM_RETRIES:
            return Command(
                update={
                    "pending_draft": None,
                    "retry_state": {
                        "kind": "claim",
                        "count": count + 1,
                        "hint": (
                            f"提交理赔时保单核验未通过（{error.message}）。"
                            "请调用 list_my_policies 确认保障期间，并引导用户核对保单与出险时间。"
                        ),
                    },
                },
                goto="claim",
            )
        return {
            **cleared,
            "messages": [AIMessage(f"提交理赔申请失败：{error.message}。")],
        }

    amount_text = (
        f"¥{created.requested_amount:,.2f}" if created.requested_amount is not None else "未填写"
    )
    lines = [
        f"已为您提交理赔申请，案件号：`{created.claim_number or created.id}`",
        f"- 关联保单：{created.product_name or '保险产品'}（{created.policy_number or created.policy_id}）",
        f"- 申请理赔金额：{amount_text}",
        f"- 出险说明：{created.description}",
        f"当前状态：{CLAIM_STATUS_LABELS.get(created.status, '请查看理赔记录')}。"
        "审核结果可在「个人中心 → 理赔记录」中查看，或继续在对话中向我查询进度。",
    ]
    return {
        **cleared,
        "messages": [AIMessage("\n".join(lines))],
    }


def route_after_claim(state: InsuranceAgentState) -> str:
    """理赔子图跑完后的去向：有草稿去校验确认，否则结束本轮。"""
    if get_pending_draft(state, "claim"):
        return "validate_claim"
    return END


def register_claim_workflow(
    builder: StateGraph, *, resources: AsyncExitStack | None = None
) -> None:
    builder.add_node("claim", init_claim_agent(resources=resources))
    builder.add_node("validate_claim", validate_claim_node)
    builder.add_node("confirm_claim", confirm_claim_node)
    builder.add_conditional_edges(
        "claim",
        route_after_claim,
        {
            "validate_claim": "validate_claim",
            END: END,
        },
    )
    builder.add_edge("confirm_claim", END)
