"""转人工工单编排与请求契约的离线回归测试。"""

from contextlib import asynccontextmanager
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END
from langgraph.types import Command
from pydantic import ValidationError

from app.agents import human_handoff
from app.agents.workflows import handoff, routing
from app.agents.workflows.common import build_dialogue_context, resolve_thread_uuid
from app.modules.chat import service as chat_service
from app.modules.human_ticket.schemas import (
    format_handoff_validation_error,
    merge_handoff_payload,
)
from app.modules.human_ticket.service import HumanTicketConflictError


def valid_ticket() -> dict:
    return {
        "category": "理赔咨询",
        "reason": "住院理赔材料不清楚",
        "contact_name": "张三",
        "contact_phone": "13800138000",
        "policy_no": "POL-2026-0001",
        "preferred_time": "工作日下午",
    }


def handoff_state(**overrides) -> dict:
    payload = overrides.pop("pending_handoff", valid_ticket())
    draft_id = overrides.pop("pending_handoff_draft_id", str(uuid4()))
    retry_count = overrides.pop("retry_handoff_count", None)
    state: dict = {
        "pending_draft": (
            {"kind": "handoff", "payload": payload, "draft_id": draft_id}
            if payload is not None
            else None
        ),
        "retry_state": (
            {"kind": "handoff", "count": retry_count, "hint": None}
            if retry_count is not None
            else None
        ),
    }
    state.update(overrides)
    return state


def runtime(thread_id=None, user_id=7) -> SimpleNamespace:
    return SimpleNamespace(
        context=SimpleNamespace(user_id=user_id, thread_id=thread_id)
    )


def fake_ticket() -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid4(),
        category="理赔咨询",
        reason="住院理赔材料不清楚",
        contact_name="张三",
        contact_phone="138****8000",
        policy_no="POL-****-0001",
        preferred_time="工作日下午",
        status="open",
    )


@asynccontextmanager
async def fake_session_factory():
    yield object()


class HandoffGraphTests(unittest.IsolatedAsyncioTestCase):
    """父图中转人工两个节点与条件边的分支行为。"""

    def test_route_after_handoff_only_enters_validation_with_draft(self):
        self.assertEqual(
            handoff.route_after_handoff(
                {"pending_draft": {"kind": "handoff", "payload": valid_ticket(), "draft_id": None}}
            ),
            "validate_handoff",
        )
        self.assertEqual(handoff.route_after_handoff({"pending_draft": None}), END)
        self.assertEqual(handoff.route_after_handoff({}), END)

    async def test_validate_handoff_without_draft_clears_fields(self):
        result = await handoff.validate_handoff_node({"pending_draft": None})
        self.assertIsInstance(result, Command)
        self.assertEqual(result.goto, END)
        self.assertIsNone(result.update["pending_draft"])

    async def test_validate_handoff_signs_draft_id_and_normalizes_payload(self):
        state = handoff_state(
            pending_handoff={**valid_ticket(), "category": "  理赔咨询  "}
        )
        result = await handoff.validate_handoff_node(state)

        self.assertIsInstance(result, Command)
        self.assertEqual(result.goto, "confirm_handoff")
        draft = result.update["pending_draft"]
        self.assertEqual(draft["kind"], "handoff")
        UUID(draft["draft_id"])
        self.assertEqual(draft["payload"]["category"], "理赔咨询")
        self.assertIsNone(result.update["retry_state"])

    async def test_validate_handoff_retries_with_hidden_instruction(self):
        broken = {key: value for key, value in valid_ticket().items() if key != "contact_phone"}
        result = await handoff.validate_handoff_node(
            handoff_state(pending_handoff=broken, retry_handoff_count=0)
        )

        self.assertIsInstance(result, Command)
        self.assertEqual(result.goto, "human_handoff")
        self.assertIsNone(result.update["pending_draft"])
        self.assertNotIn("messages", result.update)
        retry = result.update["retry_state"]
        self.assertEqual(retry["kind"], "handoff")
        self.assertEqual(retry["count"], 1)
        self.assertIn("工单草稿未通过校验", retry["hint"])

    async def test_validate_handoff_stops_after_retry_limit(self):
        broken = {key: value for key, value in valid_ticket().items() if key != "contact_phone"}
        result = await handoff.validate_handoff_node(
            handoff_state(
                pending_handoff=broken,
                retry_handoff_count=handoff.MAX_HANDOFF_RETRIES,
            )
        )

        self.assertIsInstance(result, Command)
        self.assertEqual(result.goto, END)
        self.assertIn("暂未生成人工服务工单", result.update["messages"][0].text)
        self.assertIsNone(result.update["retry_state"])

    async def test_confirm_handoff_discard_does_not_create_ticket(self):
        with patch.object(handoff, "interrupt", return_value={"action": "discard"}):
            result = await handoff.confirm_handoff_node(handoff_state(), runtime())

        self.assertIsInstance(result, dict)
        self.assertIsNone(result["pending_draft"])
        self.assertIn("已取消本次转人工申请", result["messages"][0].text)

    async def test_confirm_handoff_reject_returns_to_collection(self):
        with patch.object(
            handoff,
            "interrupt",
            return_value={"action": "reject", "reject_reason": "换个电话"},
        ):
            result = await handoff.confirm_handoff_node(handoff_state(), runtime())

        self.assertIsInstance(result, Command)
        self.assertEqual(result.goto, "human_handoff")
        self.assertIsNone(result.update["pending_draft"])

    async def test_confirm_handoff_approve_creates_ticket_with_thread_and_draft(self):
        thread_id = uuid4()
        state = handoff_state()
        ticket = fake_ticket()
        service = SimpleNamespace(create_or_get_ticket=AsyncMock(return_value=ticket))
        from app.agents.dependencies import agent_deps_scope

        with (
            patch.object(handoff, "interrupt", return_value={"action": "approve"}),
            agent_deps_scope(
                session_factory=fake_session_factory,
                human_ticket_service_builder=lambda _session: service,
            ),
        ):
            result = await handoff.confirm_handoff_node(state, runtime(thread_id))

        self.assertIsInstance(result, dict)
        self.assertIsNone(result["pending_draft"])
        self.assertIn(str(ticket.id), result["messages"][0].text)
        self.assertIn("待受理", result["messages"][0].text)
        service.create_or_get_ticket.assert_awaited_once()
        kwargs = service.create_or_get_ticket.await_args.kwargs
        self.assertEqual(kwargs["user_id"], 7)
        self.assertEqual(kwargs["thread_id"], thread_id)
        self.assertEqual(kwargs["draft_id"], UUID(state["pending_draft"]["draft_id"]))
        self.assertEqual(kwargs["data"].contact_phone, "13800138000")

    async def test_confirm_handoff_approve_applies_validated_overrides(self):
        ticket = fake_ticket()
        service = SimpleNamespace(create_or_get_ticket=AsyncMock(return_value=ticket))
        from app.agents.dependencies import agent_deps_scope

        with (
            patch.object(
                handoff,
                "interrupt",
                return_value={
                    "action": "approve",
                    "payload": {
                        "contact_phone": "13900139000",
                        "preferred_time": "周末上午",
                    },
                },
            ),
            agent_deps_scope(
                session_factory=fake_session_factory,
                human_ticket_service_builder=lambda _session: service,
            ),
        ):
            result = await handoff.confirm_handoff_node(
                handoff_state(), runtime(uuid4())
            )

        self.assertIn(str(ticket.id), result["messages"][0].text)
        data = service.create_or_get_ticket.await_args.kwargs["data"]
        self.assertEqual(data.contact_phone, "13900139000")
        self.assertEqual(data.preferred_time, "周末上午")

    async def test_confirm_handoff_invalid_override_returns_to_collection(self):
        service = SimpleNamespace(create_or_get_ticket=AsyncMock())
        from app.agents.dependencies import agent_deps_scope

        with (
            patch.object(
                handoff,
                "interrupt",
                return_value={"action": "approve", "payload": {"contact_phone": "abc"}},
            ),
            agent_deps_scope(
                session_factory=fake_session_factory,
                human_ticket_service_builder=lambda _session: service,
            ),
        ):
            result = await handoff.confirm_handoff_node(
                handoff_state(), runtime(uuid4())
            )

        self.assertIsInstance(result, Command)
        self.assertEqual(result.goto, "human_handoff")
        service.create_or_get_ticket.assert_not_awaited()

    async def test_confirm_handoff_rejects_unresolvable_draft_id(self):
        state = handoff_state(pending_handoff_draft_id="not-a-uuid")
        with patch.object(handoff, "interrupt", return_value={"action": "approve"}):
            result = await handoff.confirm_handoff_node(state, runtime(uuid4()))

        self.assertIsInstance(result, dict)
        self.assertIn("草稿标识异常", result["messages"][0].text)

    async def test_confirm_handoff_conflict_returns_friendly_message(self):
        service = SimpleNamespace(
            create_or_get_ticket=AsyncMock(side_effect=HumanTicketConflictError())
        )
        from app.agents.dependencies import agent_deps_scope

        with (
            patch.object(handoff, "interrupt", return_value={"action": "approve"}),
            agent_deps_scope(
                session_factory=fake_session_factory,
                human_ticket_service_builder=lambda _session: service,
            ),
        ):
            result = await handoff.confirm_handoff_node(
                handoff_state(), runtime(uuid4())
            )

        self.assertIsInstance(result, dict)
        self.assertIn("已关联其他会话记录", result["messages"][0].text)

    def test_resolve_thread_uuid_prefers_context_then_config(self):
        thread_id = uuid4()
        self.assertEqual(
            resolve_thread_uuid(runtime(thread_id), None), thread_id
        )
        self.assertEqual(
            resolve_thread_uuid(runtime(str(thread_id)), None), thread_id
        )
        self.assertEqual(
            resolve_thread_uuid(
                runtime(None), {"configurable": {"thread_id": str(thread_id)}}
            ),
            thread_id,
        )
        self.assertIsNone(resolve_thread_uuid(runtime(None), None))

    async def test_route_node_clears_stale_handoff_draft(self):
        router = SimpleNamespace(
            route=AsyncMock(return_value="您好，请问需要什么帮助？")
        )
        command = await routing.route_node(
            {
                "messages": [HumanMessage(content="你好")],
                "active_workflow": "human_handoff",
                "pending_draft": {
                    "kind": "handoff",
                    "payload": valid_ticket(),
                    "draft_id": "stale",
                },
                "retry_state": {"kind": "handoff", "count": 1, "hint": None},
            },
            router=router,
        )
        self.assertIsNone(command.update["pending_draft"])
        self.assertIsNone(command.update["retry_state"])


class HandoffContractTests(unittest.TestCase):
    """SSE 决策入口的中断类型识别与工单载荷校验。"""

    @staticmethod
    def interrupt_of(value) -> SimpleNamespace:
        return SimpleNamespace(value=value)

    def test_extract_interrupt_type_handles_explicit_and_legacy_payloads(self):
        self.assertEqual(
            chat_service._extract_interrupt_type({"interrupt_type": "handoff_confirm"}),
            "handoff_confirm",
        )
        self.assertEqual(
            chat_service._extract_interrupt_type({"ticket": {}}), "handoff_confirm"
        )
        self.assertEqual(
            chat_service._extract_interrupt_type({"plan": {}}), "plan_confirm"
        )
        self.assertEqual(chat_service._extract_interrupt_type("legacy"), "plan_confirm")

    def test_decision_message_text_covers_both_interrupt_types(self):
        self.assertEqual(
            chat_service._decision_message_text(
                "handoff_confirm", {"action": "approve"}
            ),
            "确认提交人工服务工单",
        )
        self.assertIn(
            "补充说明：换个电话",
            chat_service._decision_message_text(
                "handoff_confirm",
                {"action": "reject", "reject_reason": "换个电话"},
            ),
        )
        self.assertIn(
            "取消本次转人工申请",
            chat_service._decision_message_text("handoff_confirm", {"action": "discard"}),
        )
        self.assertEqual(
            chat_service._decision_message_text("plan_confirm", {"action": "approve"}),
            "确认保存保险方案",
        )

    def test_validate_decision_payload_rejects_invalid_handoff_override(self):
        interrupt = self.interrupt_of(
            {"interrupt_type": "handoff_confirm", "ticket": valid_ticket()}
        )
        with self.assertRaises(chat_service.InvalidHandoffPayloadError):
            chat_service.ChatService._validate_decision_payload(
                (interrupt,), {"action": "approve", "payload": {"contact_phone": "abc"}}
            )

        # 合法覆盖、非 approve 决策与方案确认中断都不应触发工单校验。
        chat_service.ChatService._validate_decision_payload(
            (interrupt,),
            {"action": "approve", "payload": {"contact_phone": "13900139000"}},
        )
        chat_service.ChatService._validate_decision_payload(
            (interrupt,), {"action": "discard"}
        )
        chat_service.ChatService._validate_decision_payload(
            (self.interrupt_of({"plan": {}, "draft_id": "x"}),),
            {"action": "approve", "payload": {"anything": 1}},
        )

    def test_merge_handoff_payload_ignores_non_editable_fields(self):
        merged = merge_handoff_payload(
            valid_ticket(),
            {
                "contact_phone": "13900139000",
                "thread_id": "spoofed",
                "draft_id": "spoofed",
            },
        )
        self.assertEqual(merged.contact_phone, "13900139000")
        self.assertIsNone(merged.thread_id)
        self.assertIsNone(merged.draft_id)

    def test_validation_error_is_reported_with_chinese_field_labels(self):
        with self.assertRaises(ValidationError) as caught:
            merge_handoff_payload({"category": "咨询"}, None)
        message = format_handoff_validation_error(caught.exception)
        self.assertIn("联系姓名不能为空", message)


class HandoffReasonPerspectiveTests(unittest.TestCase):
    """工单问题描述的用户视角约束在提示词、工具与字段 schema 中保持一致。"""

    def test_reason_perspective_is_declared_in_all_model_contracts(self):
        from app.agents import human_handoff
        from app.agents.tools import save_handoff_draft
        from app.modules.human_ticket.schemas import (
            HandoffTicketCreate,
            HandoffTicketDraft,
        )

        self.assertIn("第一人称", human_handoff.SYSTEM_PROMPT)
        self.assertIn("第三人称", human_handoff.SYSTEM_PROMPT)
        self.assertIn("第一人称", save_handoff_draft.description or "")
        for model in (HandoffTicketDraft, HandoffTicketCreate):
            description = model.model_fields["reason"].description or ""
            self.assertIn("第一人称", description)

    def test_async_callback_boundary_is_declared_in_prompt(self):
        from app.agents import human_handoff

        prompt = human_handoff.SYSTEM_PROMPT
        self.assertIn("异步人工服务工单", prompt)
        self.assertIn("回电", prompt)
        self.assertIn("不会转接真人坐席", prompt)
        self.assertIn("不承诺即时接入", prompt)


class HumanHandoffAgentTests(unittest.IsolatedAsyncioTestCase):
    """转人工子图消息清洗、工具轮次熔断与图运行测试。"""

    def test_dialogue_filter_keeps_prior_plain_text_and_current_turn_tools(self):
        messages = [
            HumanMessage(content="想了解百万医疗险"),
            AIMessage(
                content="",
                tool_calls=[{"name": "query_candidate_products", "args": {}, "id": "old-1"}],
            ),
            ToolMessage(content="[]", tool_call_id="old-1", name="query_candidate_products"),
            HumanMessage(content="内部纠偏", additional_kwargs={"internal_instruction": True}),
            AIMessage(content="为您找到众安尊享e生。"),
            HumanMessage(content="我想转人工，张三，13800138000"),
            AIMessage(
                content="",
                tool_calls=[{"name": "find_personal_profile", "args": {}, "id": "cur-1"}],
            ),
            ToolMessage(content='{"has_profile": false}', tool_call_id="cur-1", name="find_personal_profile"),
        ]
        filtered = build_dialogue_context(
            messages, allowed_tool_names=human_handoff._HANDOFF_TOOL_NAMES
        )
        self.assertEqual(
            [type(m).__name__ for m in filtered],
            ["HumanMessage", "AIMessage", "HumanMessage", "AIMessage", "ToolMessage"],
        )
        self.assertEqual(filtered[0].content, "想了解百万医疗险")
        self.assertEqual(filtered[1].content, "为您找到众安尊享e生。")
        self.assertEqual(filtered[2].content, "我想转人工，张三，13800138000")

    async def test_collect_handoff_stops_after_max_tool_rounds(self):
        from app.agents.schemas import InsuranceAgentContext

        class FakeModel:
            def __init__(self):
                self.calls = 0

            def bind_tools(self, tools, **kwargs):
                return self

            async def ainvoke(self, messages, **kwargs):
                self.calls += 1
                return AIMessage(content="不应再调用")

        fake_model = FakeModel()
        with patch.object(human_handoff, "build_chat_model", return_value=fake_model):
            graph = human_handoff.init_human_handoff_agent()

        repeated_tools = []
        for idx in range(human_handoff.MAX_HANDOFF_TOOL_ROUNDS):
            repeated_tools.append(
                AIMessage(
                    content="",
                    tool_calls=[{"name": "save_handoff_draft", "args": {}, "id": f"tc-{idx}"}],
                )
            )
            repeated_tools.append(
                ToolMessage(content="无效", tool_call_id=f"tc-{idx}", name="save_handoff_draft")
            )

        result = await graph.ainvoke(
            {
                "messages": [
                    HumanMessage(content="转人工"),
                    *repeated_tools,
                ]
            },
            context=InsuranceAgentContext(user_id=7, thread_id=uuid4()),
        )
        self.assertEqual(fake_model.calls, 0)
        self.assertFalse(result["messages"][-1].tool_calls)
        self.assertIn("有效联系电话", result["messages"][-1].text)

    async def test_subgraph_executes_save_handoff_draft_and_exits(self):
        class FakeModel:
            def __init__(self):
                self.calls = 0

            def bind_tools(self, tools, **kwargs):
                return self

            async def ainvoke(self, messages, **kwargs):
                self.calls += 1
                return AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "save_handoff_draft",
                            "args": {
                                "ticket": {
                                    "category": "理赔咨询",
                                    "reason": "我想查理赔进度",
                                    "contact_name": "张三",
                                    "contact_phone": "13800138000",
                                }
                            },
                            "id": "tc-save-1",
                        }
                    ],
                )

        fake_model = FakeModel()
        with patch.object(human_handoff, "build_chat_model", return_value=fake_model):
            # 用内存 checkpointer 模拟父图编译
            from langgraph.graph import START, StateGraph
            from app.agents.schemas import InsuranceAgentContext, InsuranceAgentState

            subgraph = human_handoff.init_human_handoff_agent()
            parent = StateGraph(InsuranceAgentState, context_schema=InsuranceAgentContext)
            parent.add_node("human_handoff", subgraph)
            parent.add_edge(START, "human_handoff")
            parent.add_edge("human_handoff", END)
            graph = parent.compile(checkpointer=InMemorySaver())

        output = await graph.ainvoke(
            {"messages": [HumanMessage(content="帮我转人工，张三，13800138000，我想查理赔进度")]},
            {"configurable": {"thread_id": str(uuid4())}},
            context=InsuranceAgentContext(user_id=7, thread_id=uuid4()),
        )
        self.assertEqual(fake_model.calls, 1)
        self.assertEqual(output["pending_draft"]["kind"], "handoff")
        self.assertEqual(output["pending_draft"]["payload"]["contact_name"], "张三")
        self.assertEqual(output["pending_draft"]["payload"]["contact_phone"], "13800138000")

    async def test_collect_handoff_strips_preamble_from_tool_call_message(self):
        from app.agents.schemas import InsuranceAgentContext

        class PreambleModel:
            def __init__(self):
                self.calls = 0

            def bind_tools(self, tools, **kwargs):
                return self

            async def ainvoke(self, messages, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    return AIMessage(
                        content="Let me check your profile",
                        tool_calls=[
                            {
                                "name": "find_personal_profile",
                                "args": {},
                                "id": "tc-profile",
                            }
                        ],
                    )
                return AIMessage(content="请提供您的姓名和联系电话。")

        profile_svc = SimpleNamespace(find_personal_profile=AsyncMock(return_value={"profiles": [], "has_profile": False}))
        from app.agents.dependencies import agent_deps_scope

        with (
            patch.object(human_handoff, "build_chat_model", return_value=PreambleModel()),
            agent_deps_scope(
                session_factory=fake_session_factory,
                insurance_plan_service_builder=lambda _session: profile_svc,
            ),
        ):
            graph = human_handoff.init_human_handoff_agent()
            result = await graph.ainvoke(
                {"messages": [HumanMessage(content="转人工")]},
                context=InsuranceAgentContext(user_id=7, thread_id=uuid4()),
            )
        msg = next(m for m in result["messages"] if isinstance(m, AIMessage) and m.tool_calls)
        self.assertTrue(msg.tool_calls)
        self.assertEqual(msg.content, "")


if __name__ == "__main__":
    unittest.main()
