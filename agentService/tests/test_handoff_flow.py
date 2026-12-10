"""转人工工单编排与请求契约的离线回归测试。"""

from contextlib import asynccontextmanager
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

from langchain_core.messages import HumanMessage
from langgraph.graph import END
from langgraph.types import Command
from pydantic import ValidationError

from app.agents import orchestrator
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
    state = {
        "pending_handoff": valid_ticket(),
        "pending_handoff_draft_id": str(uuid4()),
        "retry_handoff_count": None,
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
            orchestrator.route_after_handoff({"pending_handoff": valid_ticket()}),
            "validate_handoff",
        )
        self.assertEqual(orchestrator.route_after_handoff({"pending_handoff": None}), END)
        self.assertEqual(orchestrator.route_after_handoff({}), END)

    async def test_validate_handoff_without_draft_clears_fields(self):
        result = await orchestrator.validate_handoff_node({"pending_handoff": None})
        self.assertIsInstance(result, dict)
        self.assertIsNone(result["pending_handoff"])
        self.assertIsNone(result["pending_handoff_draft_id"])

    async def test_validate_handoff_signs_draft_id_and_normalizes_payload(self):
        state = handoff_state(
            pending_handoff={**valid_ticket(), "category": "  理赔咨询  "}
        )
        result = await orchestrator.validate_handoff_node(state)

        self.assertIsInstance(result, dict)
        UUID(result["pending_handoff_draft_id"])
        self.assertEqual(result["pending_handoff"]["category"], "理赔咨询")
        self.assertIsNone(result["retry_handoff_count"])

    async def test_validate_handoff_retries_with_hidden_instruction(self):
        broken = {key: value for key, value in valid_ticket().items() if key != "contact_phone"}
        result = await orchestrator.validate_handoff_node(
            handoff_state(pending_handoff=broken, retry_handoff_count=0)
        )

        self.assertIsInstance(result, Command)
        self.assertEqual(result.goto, "human_handoff")
        self.assertIsNone(result.update["pending_handoff"])
        self.assertEqual(result.update["retry_handoff_count"], 1)
        instruction = result.update["messages"][0]
        self.assertTrue(instruction.additional_kwargs.get("internal_instruction"))

    async def test_validate_handoff_stops_after_retry_limit(self):
        broken = {key: value for key, value in valid_ticket().items() if key != "contact_phone"}
        result = await orchestrator.validate_handoff_node(
            handoff_state(
                pending_handoff=broken,
                retry_handoff_count=orchestrator.MAX_REJECT_RETRY,
            )
        )

        self.assertIsInstance(result, Command)
        self.assertEqual(result.goto, END)
        self.assertIn("暂未生成人工服务工单", result.update["messages"][0].text)
        self.assertIsNone(result.update["retry_handoff_count"])

    async def test_confirm_handoff_discard_does_not_create_ticket(self):
        with patch.object(orchestrator, "interrupt", return_value={"action": "discard"}):
            result = await orchestrator.confirm_handoff_node(handoff_state(), runtime())

        self.assertIsInstance(result, dict)
        self.assertIsNone(result["pending_handoff"])
        self.assertIn("已取消本次转人工申请", result["messages"][0].text)

    async def test_confirm_handoff_reject_returns_to_collection(self):
        with patch.object(
            orchestrator,
            "interrupt",
            return_value={"action": "reject", "reject_reason": "换个电话"},
        ):
            result = await orchestrator.confirm_handoff_node(handoff_state(), runtime())

        self.assertIsInstance(result, Command)
        self.assertEqual(result.goto, "human_handoff")
        self.assertIsNone(result.update["pending_handoff"])

    async def test_confirm_handoff_approve_creates_ticket_with_thread_and_draft(self):
        thread_id = uuid4()
        state = handoff_state()
        ticket = fake_ticket()
        service = SimpleNamespace(create_or_get_ticket=AsyncMock(return_value=ticket))
        with (
            patch.object(orchestrator, "interrupt", return_value={"action": "approve"}),
            patch.object(orchestrator, "AsyncSessionFactory", fake_session_factory),
            patch.object(orchestrator, "HumanTicketService", return_value=service),
        ):
            result = await orchestrator.confirm_handoff_node(state, runtime(thread_id))

        self.assertIsInstance(result, dict)
        self.assertIsNone(result["pending_handoff"])
        self.assertIn(str(ticket.id), result["messages"][0].text)
        self.assertIn("待受理", result["messages"][0].text)
        service.create_or_get_ticket.assert_awaited_once()
        kwargs = service.create_or_get_ticket.await_args.kwargs
        self.assertEqual(kwargs["user_id"], 7)
        self.assertEqual(kwargs["thread_id"], thread_id)
        self.assertEqual(kwargs["draft_id"], UUID(state["pending_handoff_draft_id"]))
        self.assertEqual(kwargs["data"].contact_phone, "13800138000")

    async def test_confirm_handoff_approve_applies_validated_overrides(self):
        ticket = fake_ticket()
        service = SimpleNamespace(create_or_get_ticket=AsyncMock(return_value=ticket))
        with (
            patch.object(
                orchestrator,
                "interrupt",
                return_value={
                    "action": "approve",
                    "payload": {
                        "contact_phone": "13900139000",
                        "preferred_time": "周末上午",
                    },
                },
            ),
            patch.object(orchestrator, "AsyncSessionFactory", fake_session_factory),
            patch.object(orchestrator, "HumanTicketService", return_value=service),
        ):
            result = await orchestrator.confirm_handoff_node(
                handoff_state(), runtime(uuid4())
            )

        self.assertIn(str(ticket.id), result["messages"][0].text)
        data = service.create_or_get_ticket.await_args.kwargs["data"]
        self.assertEqual(data.contact_phone, "13900139000")
        self.assertEqual(data.preferred_time, "周末上午")

    async def test_confirm_handoff_invalid_override_returns_to_collection(self):
        service = SimpleNamespace(create_or_get_ticket=AsyncMock())
        with (
            patch.object(
                orchestrator,
                "interrupt",
                return_value={"action": "approve", "payload": {"contact_phone": "abc"}},
            ),
            patch.object(orchestrator, "AsyncSessionFactory", fake_session_factory),
            patch.object(orchestrator, "HumanTicketService", return_value=service),
        ):
            result = await orchestrator.confirm_handoff_node(
                handoff_state(), runtime(uuid4())
            )

        self.assertIsInstance(result, Command)
        self.assertEqual(result.goto, "human_handoff")
        service.create_or_get_ticket.assert_not_awaited()

    async def test_confirm_handoff_rejects_unresolvable_draft_id(self):
        state = handoff_state(pending_handoff_draft_id="not-a-uuid")
        with patch.object(orchestrator, "interrupt", return_value={"action": "approve"}):
            result = await orchestrator.confirm_handoff_node(state, runtime(uuid4()))

        self.assertIsInstance(result, dict)
        self.assertIn("草稿标识异常", result["messages"][0].text)

    async def test_confirm_handoff_conflict_returns_friendly_message(self):
        service = SimpleNamespace(
            create_or_get_ticket=AsyncMock(side_effect=HumanTicketConflictError())
        )
        with (
            patch.object(orchestrator, "interrupt", return_value={"action": "approve"}),
            patch.object(orchestrator, "AsyncSessionFactory", fake_session_factory),
            patch.object(orchestrator, "HumanTicketService", return_value=service),
        ):
            result = await orchestrator.confirm_handoff_node(
                handoff_state(), runtime(uuid4())
            )

        self.assertIsInstance(result, dict)
        self.assertIn("已关联其他会话记录", result["messages"][0].text)

    def test_resolve_thread_uuid_prefers_context_then_config(self):
        thread_id = uuid4()
        self.assertEqual(
            orchestrator._resolve_thread_uuid(runtime(thread_id), None), thread_id
        )
        self.assertEqual(
            orchestrator._resolve_thread_uuid(runtime(str(thread_id)), None), thread_id
        )
        self.assertEqual(
            orchestrator._resolve_thread_uuid(
                runtime(None), {"configurable": {"thread_id": str(thread_id)}}
            ),
            thread_id,
        )
        self.assertIsNone(orchestrator._resolve_thread_uuid(runtime(None), None))

    async def test_route_node_clears_stale_handoff_draft(self):
        router = SimpleNamespace(
            route=AsyncMock(return_value="您好，请问需要什么帮助？")
        )
        command = await orchestrator.route_node(
            {
                "messages": [HumanMessage(content="你好")],
                "active_workflow": "human_handoff",
                "pending_handoff": valid_ticket(),
                "pending_handoff_draft_id": "stale",
            },
            router=router,
        )
        self.assertIsNone(command.update["pending_handoff"])
        self.assertIsNone(command.update["pending_handoff_draft_id"])
        self.assertIsNone(command.update["retry_handoff_count"])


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


if __name__ == "__main__":
    unittest.main()
