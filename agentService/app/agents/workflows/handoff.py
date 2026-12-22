"""转人工工单的收集、核验、可编辑确认和提交。"""

from contextlib import AsyncExitStack
from typing import Any, Literal
from uuid import uuid4

from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableConfig
from langgraph.graph import END, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt
from pydantic import ValidationError

from app.agents.human_handoff import init_human_handoff_agent
from app.agents.schemas import InsuranceAgentContext, InsuranceAgentState
from app.agents.workflows.common import (
    clear_draft_and_retry_state,
    get_pending_draft,
    get_retry_count,
    parse_draft_uuid,
    resolve_thread_uuid,
)
from app.infra.database import AsyncSessionFactory
from app.modules.human_ticket import (
    HandoffTicketCreate,
    HumanTicketService,
    format_handoff_validation_error,
    merge_handoff_payload,
)
from app.modules.human_ticket.service import HumanTicketConflictError
from app.usecases.factories import build_human_ticket_service

_DEFAULT_HUMAN_TICKET_SERVICE = HumanTicketService

MAX_HANDOFF_RETRIES = 2


def clear_handoff_state() -> dict[str, None]:
    return clear_draft_and_retry_state()


async def validate_handoff_node(
    state: InsuranceAgentState,
) -> Command[Literal["confirm_handoff", "human_handoff", "__end__"]]:
    """在展示人工工单确认卡前校验必填信息，避免不完整草稿进入确认。"""
    draft = get_pending_draft(state, "handoff")
    pending_handoff = draft.get("payload") if draft else None
    if not pending_handoff:
        return Command(update={"pending_draft": None}, goto=END)

    try:
        validated = HandoffTicketCreate.model_validate(pending_handoff)
    except ValidationError as error:
        cleared = clear_handoff_state()
        detail = format_handoff_validation_error(error)
        count = get_retry_count(state, "handoff")
        if count < MAX_HANDOFF_RETRIES:
            return Command(
                update={
                    "pending_draft": None,
                    "retry_state": {
                        "kind": "handoff",
                        "count": count + 1,
                        "hint": (
                            f"刚才生成的工单草稿未通过校验（{detail}）。"
                            "请温和向用户追问或核实缺失/格式不符的姓名、联系电话或问题描述，"
                            "不要编造任何信息，也不要直接复述内部报错原文。"
                        ),
                    },
                },
                goto="human_handoff",
            )
        return Command(
            update={
                **cleared,
                "messages": [
                    AIMessage(
                        f"暂未生成人工服务工单（{detail}）。请提供您的姓名、有效联系电话以及具体问题，我为您重新整理提交。"
                    )
                ],
            },
            goto=END,
        )

    return Command(
        update={
            "pending_draft": {
                "kind": "handoff",
                "payload": validated.model_dump(mode="json"),
                "draft_id": str(uuid4()),
            },
            "retry_state": None,
        },
        goto="confirm_handoff",
    )


async def confirm_handoff_node(
    state: InsuranceAgentState,
    runtime: Runtime[InsuranceAgentContext],
    config: RunnableConfig | None = None,
) -> dict[str, Any] | Command:
    """展示人工工单确认卡片并支持内联编辑后幂等落库。"""
    draft = get_pending_draft(state, "handoff")
    pending_handoff = draft.get("payload") if draft else None
    draft_id = draft.get("draft_id") if draft else None
    user_id = runtime.context.user_id
    if not pending_handoff:
        return {"messages": [AIMessage("没有待确认的人工服务工单。")]}

    decision = interrupt(
        {
            "interrupt_type": "handoff_confirm",
            "draft_id": draft_id,
            "ticket": pending_handoff,
            "confirm_info": "请确认或完善人工服务工单信息，提交后将为您安排专员跟进。",
            "action": ["approve", "discard"],
        }
    )

    cleared = clear_handoff_state()
    action = decision.get("action") if isinstance(decision, dict) else None

    if action == "discard":
        return {
            **cleared,
            "messages": [
                AIMessage("已取消本次转人工申请。如有其他保险问题可以随时向我咨询。")
            ],
        }

    # 兼容旧客户端或非法 action：任何非 approve 决策一律退回受理子图重新收集。
    if action != "approve":
        return Command(
            update=cleared,
            goto="human_handoff",
        )

    override = decision.get("payload") if isinstance(decision, dict) else None
    try:
        ticket_data = merge_handoff_payload(
            pending_handoff,
            override if isinstance(override, dict) else None,
        )
    except ValidationError as error:
        detail = format_handoff_validation_error(error)
        count = get_retry_count(state, "handoff")
        if count < MAX_HANDOFF_RETRIES:
            return Command(
                update={
                    "pending_draft": None,
                    "retry_state": {
                        "kind": "handoff",
                        "count": count + 1,
                        "hint": (
                            f"提交的工单信息未通过校验（{detail}）。请提示用户补充或修正后重新调用 save_handoff_draft。"
                        ),
                    },
                },
                goto="human_handoff",
            )
        return {
            **cleared,
            "messages": [
                AIMessage(f"提交人工服务工单失败（{detail}）。请重新提供完整信息后再试。")
            ],
        }

    resolved_thread_id = resolve_thread_uuid(runtime, config)
    draft_uuid = parse_draft_uuid(draft_id)

    if resolved_thread_id is None or draft_uuid is None:
        return {
            **cleared,
            "messages": [
                AIMessage("当前会话草稿标识异常，请重新说“转人工”再试一次。")
            ],
        }

    try:
        async with AsyncSessionFactory() as session:
            ticket_service = (
                build_human_ticket_service(session)
                if HumanTicketService is _DEFAULT_HUMAN_TICKET_SERVICE
                else HumanTicketService(session)
            )
            ticket = await ticket_service.create_or_get_ticket(
                user_id=user_id,
                thread_id=resolved_thread_id,
                draft_id=draft_uuid,
                data=ticket_data,
            )
    except HumanTicketConflictError:
        return {
            **cleared,
            "messages": [
                AIMessage("该工单草稿已关联其他会话记录，请重新发起转人工申请。")
            ],
        }

    lines = [
        f"已为您创建人工服务工单，工单编号：`{ticket.id}`",
        f"- 咨询类型：{ticket.category}",
        f"- 联系人：{ticket.contact_name}（{ticket.contact_phone}）",
        f"- 问题描述：{ticket.reason}",
    ]
    if ticket.policy_no:
        lines.append(f"- 关联保单号：{ticket.policy_no}")
    if ticket.preferred_time:
        lines.append(f"- 方便联系时间：{ticket.preferred_time}")
    lines.append(
        "当前状态：待受理。人工客服专员将按预留信息尽快与您联系；您可在页面上方“人工工单”查看处理进度，也可继续向我提问。"
    )
    return {
        **cleared,
        "messages": [AIMessage("\n".join(lines))],
    }


def route_after_handoff(state: InsuranceAgentState) -> str:
    """转人工子图跑完后的去向：有草稿去校验确认，否则结束本轮等待用户回复。"""
    if get_pending_draft(state, "handoff"):
        return "validate_handoff"
    return END


def register_handoff_workflow(
    builder: StateGraph, *, resources: AsyncExitStack | None = None
) -> None:
    builder.add_node("human_handoff", init_human_handoff_agent(resources=resources))
    builder.add_node("validate_handoff", validate_handoff_node)
    builder.add_node("confirm_handoff", confirm_handoff_node)
    builder.add_conditional_edges(
        "human_handoff",
        route_after_handoff,
        {
            "validate_handoff": "validate_handoff",
            END: END,
        },
    )
    builder.add_edge("confirm_handoff", END)
