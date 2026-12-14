from contextlib import AsyncExitStack
import re
from typing import Any, Literal
from uuid import UUID, uuid4

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from langgraph.runtime import Runtime
from pydantic import ValidationError

from app.agents.claim_agent import init_claim_agent
from app.agents.human_handoff import init_human_handoff_agent
from app.agents.intent_router import IntentRouter
from app.agents.insurance_advisor import init_insurance_advisor
from app.agents.schemas import (
    InsuranceAgentContext,
    InsuranceAgentState,
    RouteResult,
    Intent
)
from app.agents.chitchat import init_chitchat_agent
from app.infra.database import AsyncSessionFactory
from app.modules.claim import (
    ClaimConflictError,
    ClaimCreate,
    ClaimService,
    PolicyNotClaimableError,
    format_claim_validation_error,
    merge_claim_payload,
)
from app.modules.human_ticket import (
    HandoffTicketCreate,
    HumanTicketService,
    format_handoff_validation_error,
    merge_handoff_payload,
)
from app.modules.human_ticket.service import HumanTicketConflictError
from app.modules.insurance_plan.schemas import InsurancePlanCreate
from app.modules.insurance_plan.service import InsurancePlanService
from app.modules.insurance_plan.exceptions import (
    InsurancePlanDraftConflictError,
    InsurancePlanNotFoundError,
    InvalidPlanProductsError,
)
from app.modules.policy.service import PolicyNotFoundError


# 拒绝方案后，模型可能只回一句"我要重新推荐"却不调用工具；
# 最多补推两次明确指令，超过上限就结束，避免无限循环。
MAX_REJECT_RETRY = 2
# 普通推荐轮次中，模型嘴上声称"已生成方案草稿/请在方案卡片确认"却漏调 save_insurance_plan 时，
# 补推一次工具调用，避免前端无卡片可点。
MAX_UNISSUED_PLAN_RETRY = 1

_UNISSUED_PLAN_CLAUSE_SPLIT_RE = re.compile(r"[。\n！？?!；;]+")
_UNISSUED_PLAN_EXCLUSION_PATTERNS = (
    re.compile(
        r"(?:暂不|未|没有|取消)[^\n。！？?!]{0,10}(?:生成|提交|保存)?[^\n。！？?!]{0,8}方案草稿"
    ),
    re.compile(r"(?:是否|能否|需要我|要我|要不要)[^\n。！？?!]*?(?:生成|整理)[^\n。！？?!]*?方案"),
    re.compile(r"(?:保存方案失败|方案草稿核对失败|校验未通过)"),
)
_UNISSUED_PLAN_CLAIM_PATTERNS = (
    re.compile(
        r"(?:已(?:经|为您|按)?|现已|并据此|据此)[^\n。！？?!]*?(?:生成|提交)[^\n。！？?!]*?方案草稿"
    ),
    re.compile(r"方案草稿(?:已|已经)(?:生成|提交|发送)"),
    re.compile(
        r"(?:请在|请于|在下方)[^\n。！？?!]*?(?:方案卡片|确认卡片|确认卡)[^\n。！？?!]*?确认"
    ),
    re.compile(
        r"(?:已|已经|现已)[^\n。！？?!]*?(?:弹出|展示|提交)[^\n。！？?!]*?(?:方案卡片|确认卡片|确认卡|草稿提交确认)"
    ),
)


def _latest_turn_ai_text(state: InsuranceAgentState) -> str:
    """提取本轮最后一条可展示 AI 文本，仅在最新真实用户消息之后查找。"""
    messages = state.get("messages") or []
    start_idx = 0
    for idx in range(len(messages) - 1, -1, -1):
        msg = messages[idx]
        if isinstance(msg, HumanMessage) and not msg.additional_kwargs.get(
            "internal_instruction"
        ):
            start_idx = idx + 1
            break

    for msg in reversed(messages[start_idx:]):
        if isinstance(msg, AIMessage) and not msg.tool_calls and msg.text:
            return msg.text
    return ""


def _claims_unissued_plan_draft(state: InsuranceAgentState) -> bool:
    """判断助手是否声称已生成方案草稿或请用户在方案卡片确认，但状态里并无草稿。"""
    text = _latest_turn_ai_text(state).strip()
    if not text:
        return False

    for raw_clause in _UNISSUED_PLAN_CLAUSE_SPLIT_RE.split(text):
        clause = raw_clause.strip()
        if not clause:
            continue
        if any(pattern.search(clause) for pattern in _UNISSUED_PLAN_EXCLUSION_PATTERNS):
            continue
        if any(pattern.search(clause) for pattern in _UNISSUED_PLAN_CLAIM_PATTERNS):
            return True
    return False


def _internal_instruction_message(content: str) -> HumanMessage:
    """构造仅用于驱动模型重做的内部提示，不在历史接口和闲聊中展示给用户。"""
    return HumanMessage(
        content=content,
        additional_kwargs={"internal_instruction": True},
    )


# 一、定义节点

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
    return {"messages": [AIMessage(
        "我不能代你投保、下单、支付或出单。保存方案不等于投保，确认保存不会扣款或让保单生效。\n\n"
        "如果已经保存了方案，可以在「我的方案」里选择产品，点击「去投保」体验模拟流程。"
        "实际投保请通过保险公司官方渠道办理。"
    )]}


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
        "pending_plan": None,
        "pending_draft_id": None,
        "retry_after_reject": None,
        "retry_unissued_plan_count": None,
        "pending_handoff": None,
        "pending_handoff_draft_id": None,
        "retry_handoff_count": None,
        "pending_claim": None,
        "pending_claim_draft_id": None,
        "retry_claim_count": None,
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
            update={**reset, "active_workflow": "chitchat", "messages": [AIMessage(content=result)]},
            goto=END,
        )
    return Command(update={**reset, "active_workflow": result.intent}, goto=result.intent)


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


# 草稿处于未投保状态。交易动作及成功声明不能用作方案卡的按钮或操作提示。
_PLAN_TRANSACTION = re.compile(
    r"(?:确认投保(?!人|信息|资料|条件|资格|意向)|提交投保|立即投保|确认支付|立即支付|立即付款|确认付款)"
    r"|(?:投保|支付|付款|扣款|下单|出单)已?成功|保单已生效|(?:已|成功)(?:为您|为你)?(?:完成)?(?:投保|支付|付款|扣款|下单|出单)"
)


_PLAN_NEGATION = re.compile(r"(?:不能|不等于|不代表|不可|不是|并非|不会|无需|不要|请勿|无法|不应|没有)(?:点击|选择|代你|代您)?$")


def _misleading_plan_action(text: str) -> bool:
    compact = re.sub(r"[\s*`“”‘’「」]+", "", text)
    for match in _PLAN_TRANSACTION.finditer(compact):
        prefix = compact[:match.start()]
        if _PLAN_NEGATION.search(prefix):
            continue
        if re.search(r"(?:保险公司|官方)(?:的)?(?:页面|渠道|网站|官网)(?:上)?(?:点击|选择)?$", prefix):
            continue
        return True
    return False


def _plan_message_update(messages: list[BaseMessage]) -> dict[str, Any]:
    """只修正本轮草稿说明，保留正常的条款回答和引用，不改旧消息。"""
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            break
        if isinstance(message, AIMessage) and not message.tool_calls and message.text:
            if not _misleading_plan_action(message.text):
                return {}
            return {"messages": [AIMessage(
                id=message.id,
                content="请核对方案卡片里的产品和预算。点击「确认保存方案」只会保存这份推荐方案，不会投保、扣款或出单。",
            )]}
    return {"messages": [AIMessage(content="请核对草稿，点击「确认保存方案」仅保存方案，不会投保或扣款。")]}


# 2.0 方案草稿入卡前校验：核对产品编号、名称、险种与在售状态，并签发草稿标识
async def validate_plan_node(
    state: InsuranceAgentState,
) -> Command[Literal["confirm_plan", "recommendation_plan", "__end__"]]:
    """在展示确认卡之前核对草稿与产品库一致性，避免错配草稿进入用户确认。"""
    pending_plan = state.get("pending_plan")
    cleared = {"pending_plan": None, "pending_draft_id": None}
    if not pending_plan:
        return Command(update=cleared, goto=END)

    try:
        plan = InsurancePlanCreate.model_validate(pending_plan)
        async with AsyncSessionFactory() as session:
            validated_plan = await InsurancePlanService(session).validate_plan_products(
                plan
            )
    except (InvalidPlanProductsError, ValueError) as error:
        count = state.get("retry_after_reject", 0) or 0
        if count < MAX_REJECT_RETRY:
            return Command(
                update={
                    **cleared,
                    "retry_after_reject": count + 1,
                    "retry_unissued_plan_count": None,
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
                "retry_unissued_plan_count": None,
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
            **_plan_message_update(state.get("messages", [])),
            "pending_plan": validated_plan.model_dump(mode="json"),
            "pending_draft_id": str(uuid4()),
            "retry_unissued_plan_count": None,
        },
        goto="confirm_plan",
    )


# 2.人工确认保险方案节点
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
    cleared: dict[str, Any] = {
        "pending_plan": None,
        "pending_draft_id": None,
        "retry_after_reject": None,
        "retry_unissued_plan_count": None,
    }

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

    # 只使用服务器签发且随检查点保存的标识，重放时不能临时生成新的键。
    thread_id = _resolve_thread_uuid(runtime, config)
    try:
        draft_uuid = UUID(str(draft_id))
    except ValueError:
        draft_uuid = None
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
            "messages": [
                AIMessage(f"保存方案失败：{error}。请告诉我您的需求，我为您重新推荐。")
            ],
        }

    return {
        **cleared,
        "messages": [AIMessage(f"保险方案保存成功，方案编号：{plan_id}\n方案保存时为未投保状态，本次保存没有下单或扣款。")],
    }


# 2.1 推荐草稿缺失兜底：拒绝重做，或模型口头声称已出方案草稿/卡片却未调用工具时补推调用。
async def retry_recommendation_node(state: InsuranceAgentState) -> Command:
    """推荐草稿缺失时驱动模型补调 save_insurance_plan，避免只有文字没有确认卡。"""
    if state.get("retry_after_reject") is not None:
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

    unissued_count = state.get("retry_unissued_plan_count", 0) or 0
    return Command(
        update={
            "retry_unissued_plan_count": unissued_count + 1,
            "messages": [
                _internal_instruction_message(
                    "你刚才在回复中声称已生成方案草稿或请用户在方案卡片确认，"
                    "但尚未实际调用 save_insurance_plan，前端没有收到确认卡片。"
                    "请立即使用本轮已查询并试算的真实 product_id、product_name、category 和试算保费，"
                    "调用 save_insurance_plan 提交方案草稿（若尚缺候选产品信息则先调用 query_candidate_products）；"
                    "若用户尚在咨询而非确认生成方案，请直接向用户追问确认，不要再写“已生成方案草稿”或“请在方案卡片确认”。"
                )
            ],
        },
        goto="recommendation_plan",
    )


def route_after_recommendation(state: InsuranceAgentState) -> str:
    """推荐子图跑完后的去向：有草稿先核验再去确认，重做或漏调工具时补推，否则结束。"""
    if state.get("pending_plan"):
        return "validate_plan"
    if state.get("retry_after_reject") is not None:
        count = state.get("retry_after_reject", 0) or 0
        if count < MAX_REJECT_RETRY:
            return "retry_recommendation"
    unissued_count = state.get("retry_unissued_plan_count", 0) or 0
    if unissued_count < MAX_UNISSUED_PLAN_RETRY and _claims_unissued_plan_draft(state):
        return "retry_recommendation"
    return END


# 3.理赔草稿核验与确认节点
async def validate_claim_node(
    state: InsuranceAgentState,
    runtime: Runtime[InsuranceAgentContext],
) -> Command[Literal["confirm_claim", "claim", "__end__"]]:
    """在展示理赔确认卡前核验保单归属、保障状态与字段合法性，并签发草稿标识。"""
    pending_claim = state.get("pending_claim")
    cleared = {"pending_claim": None, "pending_claim_draft_id": None}
    if not pending_claim:
        return Command(update=cleared, goto=END)

    user_id = runtime.context.user_id
    detail: str | None = None
    validated_draft = None
    try:
        claim_data = ClaimCreate.model_validate(pending_claim)
        async with AsyncSessionFactory() as session:
            validated_draft = await ClaimService(session).validate_claim_draft(
                user_id=user_id,
                data=claim_data,
            )
    except ValidationError as error:
        detail = format_claim_validation_error(error)
    except (PolicyNotFoundError, PolicyNotClaimableError) as error:
        detail = error.message

    if detail is not None or validated_draft is None:
        count = state.get("retry_claim_count", 0) or 0
        if count < MAX_REJECT_RETRY:
            return Command(
                update={
                    **cleared,
                    "retry_claim_count": count + 1,
                    "messages": [
                        _internal_instruction_message(
                            f"刚才生成的理赔申请草稿校验未通过（{detail}）。"
                            "请先调用 list_my_policies 核对用户保障中的有效保单列表，"
                            "温和引导用户确认有效保单并补充清晰的出险说明，不要编造保单或内部报错。"
                        )
                    ],
                },
                goto="claim",
            )
        return Command(
            update={
                **cleared,
                "retry_claim_count": None,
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
            "pending_claim": validated_draft.model_dump(mode="json"),
            "pending_claim_draft_id": str(uuid4()),
            "retry_claim_count": None,
        },
        goto="confirm_claim",
    )


async def confirm_claim_node(
    state: InsuranceAgentState,
    runtime: Runtime[InsuranceAgentContext],
    config: RunnableConfig | None = None,
) -> dict[str, Any] | Command:
    """展示理赔确认卡片并支持卡片内编辑后幂等落库。"""
    pending_claim = state.get("pending_claim")
    draft_id = state.get("pending_claim_draft_id")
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

    cleared: dict[str, Any] = {
        "pending_claim": None,
        "pending_claim_draft_id": None,
    }
    action = decision.get("action") if isinstance(decision, dict) else None

    if action == "discard":
        return {
            **cleared,
            "retry_claim_count": None,
            "messages": [
                AIMessage("已取消本次理赔申请草稿，未提交。如需继续办理可随时告诉我。")
            ],
        }

    if action != "approve":
        return Command(
            update={**cleared, "retry_claim_count": None},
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
        count = state.get("retry_claim_count", 0) or 0
        if count < MAX_REJECT_RETRY:
            return Command(
                update={
                    **cleared,
                    "retry_claim_count": count + 1,
                    "messages": [
                        _internal_instruction_message(
                            f"提交的理赔信息未通过校验（{detail}）。请提示用户补充或修正后重新调用 save_claim_draft。"
                        )
                    ],
                },
                goto="claim",
            )
        return {
            **cleared,
            "retry_claim_count": None,
            "messages": [
                AIMessage(f"提交理赔申请失败（{detail}）。请重新提供完整信息后再试。")
            ],
        }

    resolved_thread_id = _resolve_thread_uuid(runtime, config)
    try:
        draft_uuid = UUID(str(draft_id))
    except (TypeError, ValueError):
        draft_uuid = None

    if resolved_thread_id is None or draft_uuid is None:
        return {
            **cleared,
            "retry_claim_count": None,
            "messages": [
                AIMessage("当前理赔草稿标识异常，请重新说明理赔需求后再试一次。")
            ],
        }

    try:
        async with AsyncSessionFactory() as session:
            created = await ClaimService(session).create_or_get_claim_from_draft(
                user_id=user_id,
                thread_id=resolved_thread_id,
                draft_id=draft_uuid,
                data=claim_data,
            )
    except ClaimConflictError:
        return {
            **cleared,
            "retry_claim_count": None,
            "messages": [
                AIMessage("该理赔草稿已关联其他会话记录，请重新发起理赔申请。")
            ],
        }
    except (PolicyNotFoundError, PolicyNotClaimableError) as error:
        count = state.get("retry_claim_count", 0) or 0
        if count < MAX_REJECT_RETRY:
            return Command(
                update={
                    **cleared,
                    "retry_claim_count": count + 1,
                    "messages": [
                        _internal_instruction_message(
                            f"提交理赔时保单核验未通过（{error.message}）。"
                            "请调用 list_my_policies 核对用户保障中保单并引导重新选择。"
                        )
                    ],
                },
                goto="claim",
            )
        return {
            **cleared,
            "retry_claim_count": None,
            "messages": [AIMessage(f"提交理赔申请失败：{error.message}。")],
        }

    amount_text = (
        f"¥{created.amount:,.2f}" if created.amount is not None else "待核定"
    )
    lines = [
        f"已为您提交理赔申请，案件号：`{created.claim_number or created.id}`",
        f"- 关联保单：{created.product_name or '保险产品'}（{created.policy_number or created.policy_id}）",
        f"- 申请理赔金额：{amount_text}",
        f"- 出险说明：{created.description}",
        "当前状态：已提交（等待审核）。审核结果可在「个人中心 → 理赔记录」中查看，或继续在对话中向我查询进度。",
    ]
    return {
        **cleared,
        "retry_claim_count": None,
        "messages": [AIMessage("\n".join(lines))],
    }


def route_after_claim(state: InsuranceAgentState) -> str:
    """理赔子图跑完后的去向：有草稿去校验确认，否则结束本轮。"""
    if state.get("pending_claim"):
        return "validate_claim"
    return END


def _resolve_thread_uuid(
    runtime: Runtime[InsuranceAgentContext],
    config: RunnableConfig | None,
) -> UUID | None:
    context_thread_id = getattr(runtime.context, "thread_id", None)
    if isinstance(context_thread_id, UUID):
        return context_thread_id
    if isinstance(context_thread_id, str) and context_thread_id.strip():
        try:
            return UUID(context_thread_id.strip())
        except ValueError:
            return None
    configurable = (config or {}).get("configurable", {})
    raw_thread_id = configurable.get("thread_id")
    if isinstance(raw_thread_id, UUID):
        return raw_thread_id
    if isinstance(raw_thread_id, str) and raw_thread_id.strip():
        try:
            return UUID(raw_thread_id.strip())
        except ValueError:
            return None
    return None


# 5.转人工草稿入卡前校验：确认必填联系信息与格式完整，并签发草稿标识
async def validate_handoff_node(
    state: InsuranceAgentState,
) -> Command[Literal["confirm_handoff", "human_handoff", "__end__"]]:
    """在展示人工工单确认卡前校验必填信息，避免不完整草稿进入确认。"""
    pending_handoff = state.get("pending_handoff")
    cleared = {"pending_handoff": None, "pending_handoff_draft_id": None}
    if not pending_handoff:
        return Command(update=cleared, goto=END)

    try:
        validated = HandoffTicketCreate.model_validate(pending_handoff)
    except ValidationError as error:
        detail = format_handoff_validation_error(error)
        count = state.get("retry_handoff_count", 0) or 0
        if count < MAX_REJECT_RETRY:
            return Command(
                update={
                    **cleared,
                    "retry_handoff_count": count + 1,
                    "messages": [
                        _internal_instruction_message(
                            f"刚才生成的工单草稿未通过校验（{detail}）。"
                            "请温和向用户追问或核实缺失/格式不符的姓名、联系电话或问题描述，"
                            "不要编造任何信息，也不要直接复述内部报错原文。"
                        )
                    ],
                },
                goto="human_handoff",
            )
        return Command(
            update={
                **cleared,
                "retry_handoff_count": None,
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
            "pending_handoff": validated.model_dump(mode="json"),
            "pending_handoff_draft_id": str(uuid4()),
            "retry_handoff_count": None,
        },
        goto="confirm_handoff",
    )


# 5.1 转人工确认节点：只有 approve 才真正幂等创建工单
async def confirm_handoff_node(
    state: InsuranceAgentState,
    runtime: Runtime[InsuranceAgentContext],
    config: RunnableConfig | None = None,
) -> dict[str, Any] | Command:
    """展示人工工单确认卡片并支持内联编辑后幂等落库。"""
    pending_handoff = state.get("pending_handoff")
    draft_id = state.get("pending_handoff_draft_id")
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

    cleared: dict[str, Any] = {
        "pending_handoff": None,
        "pending_handoff_draft_id": None,
    }
    action = decision.get("action") if isinstance(decision, dict) else None

    if action == "discard":
        return {
            **cleared,
            "retry_handoff_count": None,
            "messages": [
                AIMessage("已取消本次转人工申请。如有其他保险问题可以随时向我咨询。")
            ],
        }

    # 兼容旧客户端或非法 action：任何非 approve 决策一律退回受理子图重新收集。
    if action != "approve":
        return Command(
            update={**cleared, "retry_handoff_count": None},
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
        count = state.get("retry_handoff_count", 0) or 0
        if count < MAX_REJECT_RETRY:
            return Command(
                update={
                    **cleared,
                    "retry_handoff_count": count + 1,
                    "messages": [
                        _internal_instruction_message(
                            f"提交的工单信息未通过校验（{detail}）。请提示用户补充或修正后重新调用 save_handoff_draft。"
                        )
                    ],
                },
                goto="human_handoff",
            )
        return {
            **cleared,
            "retry_handoff_count": None,
            "messages": [
                AIMessage(f"提交人工服务工单失败（{detail}）。请重新提供完整信息后再试。")
            ],
        }

    resolved_thread_id = _resolve_thread_uuid(runtime, config)
    try:
        draft_uuid = UUID(str(draft_id))
    except (TypeError, ValueError):
        draft_uuid = None

    if resolved_thread_id is None or draft_uuid is None:
        return {
            **cleared,
            "retry_handoff_count": None,
            "messages": [
                AIMessage("当前会话草稿标识异常，请重新说“转人工”再试一次。")
            ],
        }

    try:
        async with AsyncSessionFactory() as session:
            ticket = await HumanTicketService(session).create_or_get_ticket(
                user_id=user_id,
                thread_id=resolved_thread_id,
                draft_id=draft_uuid,
                data=ticket_data,
            )
    except HumanTicketConflictError:
        return {
            **cleared,
            "retry_handoff_count": None,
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
        "retry_handoff_count": None,
        "messages": [AIMessage("\n".join(lines))],
    }


def route_after_handoff(state: InsuranceAgentState) -> str:
    """转人工子图跑完后的去向：有草稿去校验确认，否则结束本轮等待用户回复。"""
    if state.get("pending_handoff"):
        return "validate_handoff"
    return END


# 6.fallback节点
def fallback_node(state: InsuranceAgentState) -> dict:
    return {
        "messages": [
            AIMessage(
                "我还不能确定您的需求，请说明是想咨询保险、推荐方案、办理理赔，还是直接输入“转人工”由专员为您服务。"
            )
        ]
    }


# 二、定义主Graph
def init_insurance_orchestrator(
    checkpointer: AsyncPostgresSaver,
    *,
    resources: AsyncExitStack | None = None,
):
    """初始化保险顾问主Graph"""
    router = IntentRouter(resources=resources)

    async def bound_route_node(state: InsuranceAgentState) -> Command[RouteTarget]:
        return await route_node(state, router=router)

    builder = StateGraph(InsuranceAgentState, context_schema=InsuranceAgentContext)
    builder.add_node("route", bound_route_node)
    builder.add_node("chitchat", init_chitchat_agent(resources=resources))
    builder.add_node("recommendation_plan", init_insurance_advisor(resources=resources))
    builder.add_node("purchase_guidance", purchase_guidance_node)
    builder.add_node("retry_recommendation", retry_recommendation_node)
    builder.add_node("validate_plan", validate_plan_node)
    builder.add_node("confirm_plan", confirm_plan_node)
    builder.add_node("claim", init_claim_agent(resources=resources))
    builder.add_node("validate_claim", validate_claim_node)
    builder.add_node("confirm_claim", confirm_claim_node)
    builder.add_node("human_handoff", init_human_handoff_agent(resources=resources))
    builder.add_node("validate_handoff", validate_handoff_node)
    builder.add_node("confirm_handoff", confirm_handoff_node)
    builder.add_node("fallback", fallback_node)

    builder.add_edge(START, "route")
    builder.add_edge("chitchat", END)
    builder.add_edge("purchase_guidance", END)
    # 三个 validate_* 节点只用 Command 选择确认、重试或结束。静态边会在校验失败时也触发确认。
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
    builder.add_edge("confirm_plan", END)
    builder.add_conditional_edges(
        "claim",
        route_after_claim,
        {
            "validate_claim": "validate_claim",
            END: END,
        },
    )
    builder.add_edge("confirm_claim", END)
    builder.add_conditional_edges(
        "human_handoff",
        route_after_handoff,
        {
            "validate_handoff": "validate_handoff",
            END: END,
        },
    )
    builder.add_edge("confirm_handoff", END)
    builder.add_edge("fallback", END)

    return builder.compile(checkpointer=checkpointer)
