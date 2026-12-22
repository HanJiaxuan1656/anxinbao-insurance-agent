"""智能体统一状态与共享中间件基座：收口画像预取、轮次熔断、上下文投影、过渡语清洗、证据校验与图内引用落盘。"""

from collections.abc import Awaitable, Callable, Iterable, Sequence
from contextlib import AsyncExitStack
import json
from typing import Any
from uuid import uuid4

from fastapi.encoders import jsonable_encoder
from langchain.agents import create_agent
from langchain.agents.middleware import (
    AgentMiddleware,
    ModelRequest,
    ModelResponse,
    after_agent,
    before_agent,
    before_model,
    wrap_model_call,
)
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.tools import BaseTool
from langgraph.runtime import Runtime

from app.agents.evidence import enforce_evidence
from app.agents.schemas import (
    DraftKind,
    InsuranceAgentContext,
    RetryKind,
    WorkflowAgentState,
)
from app.agents.stream_adapter import ToolPreambleFilter
from app.agents.workflows.common import (
    build_dialogue_context,
    current_turn_tool_rounds,
    extract_turn_clause_sources,
    get_pending_draft,
    get_retry_state,
    last_real_user_index,
)
from app.core.llm import register_client_cleanup
from app.core.logging import get_logger
from app.infra.database import AsyncSessionFactory
from app.modules.insurance_plan.service import InsurancePlanService
from app.usecases.factories import build_insurance_plan_service

_DEFAULT_PLAN_SERVICE = InsurancePlanService

logger = get_logger(__name__)

MAX_ADVISOR_TOOL_ROUNDS = 10
ADVISOR_TOOL_LIMIT_REPLY = (
    "本次咨询检索步骤已达上限，为避免重复查询已暂停继续检索。"
    "请补充更具体的产品名称、年龄或保障需求后再继续提问。"
)


@before_agent(state_schema=WorkflowAgentState)
async def load_profile_on_first_turn(
    state: WorkflowAgentState,
    runtime: Runtime[InsuranceAgentContext],
) -> dict[str, Any] | None:
    """在每个检查点会话的首轮模型调用前预加载一次用户画像。

    结果与标记同时入状态，查询失败时允许重试而不被误判为空画像。
    """
    if state.get("personal_profile_checked", False):
        return None

    async with AsyncSessionFactory() as session:
        plan_service = (
            build_insurance_plan_service(session)
            if InsurancePlanService is _DEFAULT_PLAN_SERVICE
            else InsurancePlanService(session)
        )
        result = await plan_service.find_personal_profile(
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


def build_draft_stop_middleware(
    *draft_kinds: DraftKind,
    name: str = "DraftStopMiddleware",
) -> AgentMiddleware[WorkflowAgentState, InsuranceAgentContext]:
    """生成草稿后立刻退出子图，避免再多触发一次模型推理。"""
    kinds = tuple(draft_kinds)

    @before_model(can_jump_to=["end"], state_schema=WorkflowAgentState, name=name)
    async def _stop_on_pending_draft(
        state: WorkflowAgentState,
        runtime: Runtime[InsuranceAgentContext],
    ) -> dict[str, Any] | None:
        if kinds and get_pending_draft(state, *kinds):
            return {"jump_to": "end"}
        return None

    return _stop_on_pending_draft


def build_tool_round_guard(
    *,
    max_rounds: int,
    limit_reply: str,
    log_label: str = "工具子图",
    name: str = "ToolRoundGuardMiddleware",
) -> AgentMiddleware[WorkflowAgentState, InsuranceAgentContext]:
    """为 ReAct 循环提供单轮工具调用上限熔断，防止无限重复调用。"""

    @before_model(can_jump_to=["end"], state_schema=WorkflowAgentState, name=name)
    async def _guard_tool_rounds(
        state: WorkflowAgentState,
        runtime: Runtime[InsuranceAgentContext],
    ) -> dict[str, Any] | None:
        if current_turn_tool_rounds(state.get("messages", [])) < max_rounds:
            return None
        logger.warning(
            f"{log_label}工具调用达到单轮上限，停止继续调工具",
            max_rounds=max_rounds,
        )
        return {
            "messages": [
                AIMessage(
                    id=f"lc_run--{uuid4()}",
                    content=limit_reply,
                )
            ],
            "retry_state": None,
            "jump_to": "end",
        }

    return _guard_tool_rounds


def build_response_cleanup_middleware(
    *,
    fallback_reply: str = "",
    log_label: str = "工具子图节点",
    name: str = "ResponseCleanupMiddleware",
) -> AgentMiddleware[WorkflowAgentState, InsuranceAgentContext]:
    """在模型响应返回最外层时清理工具过渡语、填充空白兜底回复并确保消息标识存在。"""

    @wrap_model_call(state_schema=WorkflowAgentState, name=name)
    async def _cleanup_model_response(
        request: ModelRequest[InsuranceAgentContext],
        handler: Callable[
            [ModelRequest[InsuranceAgentContext]],
            Awaitable[ModelResponse[Any]],
        ],
    ) -> ModelResponse[Any]:
        response = await handler(request)
        if not response.result:
            if fallback_reply:
                return ModelResponse(
                    result=[AIMessage(id=f"lc_run--{uuid4()}", content=fallback_reply)],
                    structured_response=response.structured_response,
                )
            return response

        updated: list[BaseMessage] = []
        for message in response.result:
            if not isinstance(message, AIMessage):
                updated.append(message)
                continue

            updates: dict[str, Any] = {}
            if not message.id:
                updates["id"] = f"lc_run--{uuid4()}"

            if message.tool_calls:
                # 仅清空会被流式前置过滤器拦截的工具过渡语；实质性前置文案保留以确保流式与历史一致。
                if ToolPreambleFilter.is_suppressed_tool_text(message.text):
                    updates["content"] = ""
            elif not message.text and fallback_reply:
                updates["content"] = fallback_reply

            final_msg = message.model_copy(update=updates) if updates else message
            logger.info(
                f"{log_label}响应完成",
                has_tool_calls=bool(final_msg.tool_calls),
            )
            updated.append(final_msg)

        return ModelResponse(
            result=updated,
            structured_response=response.structured_response,
        )

    return _cleanup_model_response


def build_dialogue_projection_middleware(
    *,
    allowed_tool_names: Iterable[str],
    retry_kinds: tuple[RetryKind, ...] = (),
    strip_refs: bool = False,
    name: str = "DialogueProjectionMiddleware",
) -> AgentMiddleware[WorkflowAgentState, InsuranceAgentContext]:
    """每跳模型调用前投影隔离上下文并临时注入重试提示，不污染持久化历史。"""
    allowed = frozenset(allowed_tool_names)

    @wrap_model_call(state_schema=WorkflowAgentState, name=name)
    async def _project_dialogue(
        request: ModelRequest[InsuranceAgentContext],
        handler: Callable[
            [ModelRequest[InsuranceAgentContext]],
            Awaitable[ModelResponse[Any]],
        ],
    ) -> ModelResponse[Any]:
        state = request.state or {}
        retry_state = get_retry_state(state, *retry_kinds) if retry_kinds else None
        raw_messages = list(request.messages)
        retry_anchor = state.get("retry_anchor")
        hint_id = (
            f"retry-{retry_state['kind']}-{int(retry_state.get('count') or 0)}"
            if retry_state and retry_state.get("hint")
            else None
        )
        dialogue = build_dialogue_context(
            raw_messages,
            allowed_tool_names=allowed,
            strip_refs=strip_refs,
            retry_state=retry_state,
            retry_anchor=retry_anchor,
            hint_id=hint_id,
        )
        return await handler(request.override(messages=dialogue))

    return _project_dialogue


def build_retry_anchor_middleware(
    *,
    name: str = "RetryAnchorMiddleware",
) -> AgentMiddleware[WorkflowAgentState, InsuranceAgentContext]:
    """进入子图时记录当前尝试起点，使内部纠偏提示与证据校验作用域保持稳定。"""

    @before_agent(state_schema=WorkflowAgentState, name=name)
    async def _mark_retry_anchor(
        state: WorkflowAgentState,
        runtime: Runtime[InsuranceAgentContext],
    ) -> dict[str, Any] | None:
        return {"retry_anchor": len(state.get("messages", []))}

    return _mark_retry_anchor


def _latest_turn_display_reply(messages: Sequence[BaseMessage]) -> AIMessage | None:
    """选取当前用户轮次中最后一条用于承载条款引用的 AI 回复。"""
    msg_list = list(messages)
    idx = last_real_user_index(msg_list)
    scoped = msg_list[idx:] if idx >= 0 else msg_list
    for message in reversed(scoped):
        if isinstance(message, AIMessage) and not message.tool_calls and message.text:
            return message
    for message in reversed(scoped):
        if isinstance(message, AIMessage) and message.text:
            return message
    return None


def build_turn_finalize_middleware(
    *,
    draft_kinds: tuple[DraftKind, ...] = (),
    retry_kinds: tuple[RetryKind, ...] = (),
    defer_on_retry_hint: bool = False,
    name: str = "TurnFinalizeMiddleware",
) -> AgentMiddleware[WorkflowAgentState, InsuranceAgentContext]:
    """统一子图收尾：在确定不继续重做后于图内绑定本轮引用，并清理已完结的 retry_state。"""

    @after_agent(state_schema=WorkflowAgentState, name=name)
    async def _finalize_turn(
        state: WorkflowAgentState,
        runtime: Runtime[InsuranceAgentContext],
    ) -> dict[str, Any] | None:
        retry = get_retry_state(state, *retry_kinds) if retry_kinds else None
        has_draft = bool(draft_kinds and get_pending_draft(state, *draft_kinds))
        if defer_on_retry_hint and not has_draft and retry and retry.get("hint"):
            # 后置业务护栏已排队父图重做时，暂不落盘引用，也不提前清空 retry_state。
            return None

        update: dict[str, Any] = {"retry_anchor": None}
        has_draft = bool(draft_kinds and get_pending_draft(state, *draft_kinds))
        if retry is not None and not has_draft:
            update["retry_state"] = None
        elif has_draft and retry is not None and retry.get("hint"):
            # 草稿已生成（例如 claim/handoff 草稿即停），清掉一次性 hint 保留 count 供后续校验节点计数。
            update["retry_state"] = {
                "kind": retry["kind"],
                "count": int(retry.get("count") or 0),
                "hint": None,
            }

        messages = list(state.get("messages", []))
        sources = extract_turn_clause_sources(messages)
        if sources:
            reply = _latest_turn_display_reply(messages)
            if reply is not None:
                if reply.id:
                    update["additional_info"] = {reply.id: sources}
                else:
                    msg_id = f"lc_run--{uuid4()}"
                    identified = reply.model_copy(update={"id": msg_id})
                    update["messages"] = [identified]
                    update["additional_info"] = {msg_id: sources}

        return update or None

    return _finalize_turn


def build_workflow_agent(
    *,
    model: Any,
    tools: Sequence[BaseTool],
    system_prompt: str,
    max_tool_rounds: int,
    tool_limit_reply: str,
    fallback_reply: str = "",
    draft_kinds: tuple[DraftKind, ...] = (),
    stop_on_draft_kinds: tuple[DraftKind, ...] = (),
    retry_kinds: tuple[RetryKind, ...] = (),
    defer_on_retry_hint: bool = False,
    strip_refs: bool = False,
    log_label: str = "工具子图",
    name_prefix: str = "Workflow",
    before_middleware: Sequence[AgentMiddleware[Any, Any]] = (),
    after_middleware: Sequence[AgentMiddleware[Any, Any]] = (),
    resources: AsyncExitStack | None = None,
    checkpointer: bool | object = False,
    agent_factory: Callable[..., Any] = create_agent,
):
    """统一构建基于 create_agent + 共享中间件栈的工具智能体子图。"""
    register_client_cleanup(model, resources)

    tool_list = list(tools)
    tool_names = frozenset(tool.name for tool in tool_list)

    # after_agent 按 middleware 逆序执行：
    # 先执行业务专属后置护栏（after_middleware），再执行通用的引用落盘与状态收尾（finalize）。
    stack: list[AgentMiddleware[Any, Any]] = [
        *before_middleware,
        build_retry_anchor_middleware(name=f"{name_prefix}RetryAnchorMiddleware"),
        build_turn_finalize_middleware(
            draft_kinds=draft_kinds,
            retry_kinds=retry_kinds,
            defer_on_retry_hint=defer_on_retry_hint,
            name=f"{name_prefix}TurnFinalizeMiddleware",
        ),
        *after_middleware,
    ]
    if stop_on_draft_kinds:
        stack.append(
            build_draft_stop_middleware(
                *stop_on_draft_kinds,
                name=f"{name_prefix}DraftStopMiddleware",
            )
        )
    stack.append(
        build_tool_round_guard(
            max_rounds=max_tool_rounds,
            limit_reply=tool_limit_reply,
            log_label=log_label,
            name=f"{name_prefix}ToolRoundGuardMiddleware",
        )
    )
    stack.append(
        build_response_cleanup_middleware(
            fallback_reply=fallback_reply,
            log_label=log_label,
            name=f"{name_prefix}ResponseCleanupMiddleware",
        )
    )
    if "query_product_clause" in tool_names:
        stack.append(enforce_evidence)
    stack.append(
        build_dialogue_projection_middleware(
            allowed_tool_names=tool_names,
            retry_kinds=retry_kinds,
            strip_refs=strip_refs,
            name=f"{name_prefix}DialogueProjectionMiddleware",
        )
    )

    return agent_factory(
        model=model,
        tools=tool_list,
        system_prompt=system_prompt,
        middleware=stack,
        state_schema=WorkflowAgentState,
        checkpointer=checkpointer,
        context_schema=InsuranceAgentContext,
    )
