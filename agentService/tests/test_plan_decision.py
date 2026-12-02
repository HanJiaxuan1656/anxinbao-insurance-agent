"""confirm_plan_node 三种决策分支的离线测试：approve / reject / discard。"""

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    HumanMessage,
    ToolMessage,
)
from langgraph.types import Command

from app.agents import chitchat, orchestrator
from app.agents.schemas import RouteResult
from app.modules.insurance_plan.exceptions import InvalidPlanProductsError
from app.modules.insurance_plan.schemas import (
    InsurancePlanItemRead,
    InsurancePlanRead,
)
from collaboration_fixtures import reviewed_state, install_current_evidence_store


def pending_plan() -> dict:
    return {
        "_draft_id": "a" * 32,
        "plan_name": "测试方案",
        "items": [
            {
                "product_id": 1,
                "product_name": "测试医疗险",
                "category": "medical",
            }
        ],
    }


def runtime() -> SimpleNamespace:
    return SimpleNamespace(context=SimpleNamespace(user_id=7))


class PlanDecisionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.clauses = install_current_evidence_store(self)

    async def test_reject_returns_command_back_to_recommendation(self):
        state = {**reviewed_state(pending_plan()), "retry_after_reject": None}
        with patch.object(orchestrator, "interrupt", return_value={
            "action": "reject",
            "draft_id": "a" * 32,
            "reject_reason": "预算太高",
        }):
            result = await orchestrator.confirm_plan_node(state, runtime())

        self.assertIsInstance(result, Command)
        self.assertEqual(result.goto, "recommendation_plan")
        self.assertIsNone(result.update["pending_plan"])
        self.assertEqual(result.update["retry_after_reject"], 0)

    async def test_discard_ends_without_recommendation_or_new_draft(self):
        state = {**reviewed_state(pending_plan()), "retry_after_reject": None}
        with patch.object(orchestrator, "interrupt", return_value={"action": "discard", "draft_id": "a" * 32}):
            result = await orchestrator.confirm_plan_node(state, runtime())

        self.assertIsInstance(result, dict)
        self.assertNotIsInstance(result, Command)
        self.assertIsNone(result["pending_plan"])
        self.assertIsNone(result["retry_after_reject"])
        self.assertTrue(any(isinstance(m, AIMessage) for m in result["messages"]))

    async def test_approve_still_saves_and_clears_draft(self):
        state = {**reviewed_state(pending_plan()), "retry_after_reject": 0}

        @asynccontextmanager
        async def fake_session_factory():
            yield object()

        service = SimpleNamespace(create_plan=AsyncMock(return_value="plan-1"))
        with (
            patch.object(orchestrator, "interrupt", return_value={"action": "approve", "draft_id": "a" * 32}),
            patch.object(orchestrator, "AsyncSessionFactory", fake_session_factory),
            patch.object(orchestrator, "InsurancePlanService", return_value=service),
        ):
            result = await orchestrator.confirm_plan_node(state, runtime())

        self.assertIsInstance(result, dict)
        self.assertIsNone(result["pending_plan"])
        self.assertIsNone(result["retry_after_reject"])
        self.assertIn("plan-1", result["messages"][0].text)
        service.create_plan.assert_awaited_once()

    async def test_approve_emits_plan_items_when_get_plan_is_available(self):
        state = {**reviewed_state(pending_plan()), "retry_after_reject": None}
        plan_id = uuid4()
        item_id = uuid4()
        now = datetime.now(timezone.utc)
        saved_plan = InsurancePlanRead(
            id=plan_id,
            plan_name="测试方案",
            summary="说明",
            insured_profile={},
            annual_premium_budget=Decimal("500.00"),
            status="uninsured",
            created_at=now,
            updated_at=now,
            items=[
                InsurancePlanItemRead(
                    id=item_id,
                    product_id=1,
                    product_name="测试医疗险",
                    category="medical",
                    priority=1,
                    recommendation_reason="基础医疗",
                    annual_premium_budget=Decimal("500.00"),
                    status="uninsured",
                )
            ],
        )

        @asynccontextmanager
        async def fake_session_factory():
            yield object()

        service = SimpleNamespace(
            create_plan=AsyncMock(return_value=plan_id),
            get_plan=AsyncMock(return_value=saved_plan),
        )
        with (
            patch.object(orchestrator, "interrupt", return_value={"action": "approve", "draft_id": "a" * 32}),
            patch.object(orchestrator, "AsyncSessionFactory", fake_session_factory),
            patch.object(orchestrator, "InsurancePlanService", return_value=service),
            patch.object(orchestrator, "emit_additional_info") as emit,
        ):
            result = await orchestrator.confirm_plan_node(state, runtime())

        self.assertIn(str(plan_id), result["messages"][0].text)
        emit.assert_called_once()
        payload = emit.call_args.args[0]
        self.assertEqual(payload["plan_items"][0]["plan_id"], str(plan_id))
        self.assertEqual(payload["plan_items"][0]["id"], str(item_id))
        self.assertEqual(payload["plan_items"][0]["status"], "uninsured")

    async def test_approve_invalid_products_returns_fallback_message_when_retry_exhausted(self):
        state = {
            **reviewed_state(pending_plan()),
            "retry_after_reject": orchestrator.MAX_REJECT_RETRY,
        }

        @asynccontextmanager
        async def fake_session_factory():
            yield object()

        service = SimpleNamespace(
            create_plan=AsyncMock(side_effect=InvalidPlanProductsError("产品已下架"))
        )
        with (
            patch.object(orchestrator, "interrupt", return_value={"action": "approve", "draft_id": "a" * 32}),
            patch.object(orchestrator, "AsyncSessionFactory", fake_session_factory),
            patch.object(orchestrator, "InsurancePlanService", return_value=service),
        ):
            result = await orchestrator.confirm_plan_node(state, runtime())

        self.assertIsInstance(result, dict)
        self.assertIsNone(result["pending_plan"])
        self.assertIsNone(result["retry_after_reject"])
        self.assertIn("保存方案失败", result["messages"][0].text)

    async def test_unreviewed_draft_cannot_display_confirmation_or_save(self):
        with (
            patch.object(orchestrator, "interrupt", side_effect=AssertionError("unreviewed draft exposed confirmation")) as pause,
            patch.object(orchestrator, "AsyncSessionFactory", side_effect=AssertionError("unreviewed draft reached database")) as sessions,
        ):
            result = await orchestrator.confirm_plan_node({"pending_plan": pending_plan()}, runtime())

        pause.assert_not_called()
        sessions.assert_not_called()
        self.assertIsNone(result["pending_plan"])
        self.assertIsNone(result["review_approval"])
        self.assertIn("复核已失效", result["messages"][0].text)

    async def test_changed_draft_cannot_reuse_an_existing_review_seal(self):
        state = reviewed_state(pending_plan())
        state["pending_plan"]["plan_name"] = "复核后被替换的方案"
        with (
            patch.object(orchestrator, "interrupt", side_effect=AssertionError("changed draft exposed confirmation")) as pause,
            patch.object(orchestrator, "AsyncSessionFactory", side_effect=AssertionError("changed draft reached database")) as sessions,
        ):
            result = await orchestrator.confirm_plan_node(state, runtime())

        pause.assert_not_called()
        sessions.assert_not_called()
        self.assertIsNone(result["pending_plan"])
        self.assertIsNone(result["review_approval"])
        self.assertIn("复核已失效", result["messages"][0].text)

    async def test_route_node_clears_stale_pending_plan_for_both_rule_and_llm_routes(self):
        rule_router = SimpleNamespace(route=AsyncMock(return_value="您好，请问需要什么帮助？"))
        rule_cmd = await orchestrator.route_node(
            {
                "messages": [HumanMessage(content="你好")],
                "active_workflow": "recommendation_plan",
                "pending_plan": pending_plan(),
            },
            router=rule_router,
        )
        self.assertIn("pending_plan", rule_cmd.update)
        self.assertIsNone(rule_cmd.update["pending_plan"])

        llm_router = SimpleNamespace(
            route=AsyncMock(return_value=RouteResult(intent="recommendation_plan", reason="条款咨询"))
        )
        llm_cmd = await orchestrator.route_node(
            {
                "messages": [HumanMessage(content="达尔文12号等待期多久")],
                "active_workflow": "recommendation_plan",
                "pending_plan": pending_plan(),
            },
            router=llm_router,
        )
        self.assertIn("pending_plan", llm_cmd.update)
        self.assertIsNone(llm_cmd.update["pending_plan"])

    async def test_handoff_collection_keeps_followup_details_in_handoff_workflow(self):
        router = SimpleNamespace(
            route=AsyncMock(
                return_value=RouteResult(intent="claim", reason="理赔材料咨询")
            )
        )
        command = await orchestrator.route_node(
            {
                "messages": [
                    HumanMessage(content="转人工"),
                    AIMessage(content="请补充具体理赔问题和选填联系资料。"),
                    HumanMessage(content="理赔材料不知道如何准备"),
                ],
                "active_workflow": "human_handoff",
                "pending_handoff": None,
            },
            router=router,
        )

        self.assertEqual(command.goto, "human_handoff")
        self.assertEqual(command.update["active_workflow"], "human_handoff")

    async def test_explicit_handoff_cancellation_allows_normal_routing(self):
        router = SimpleNamespace(
            route=AsyncMock(
                return_value=RouteResult(intent="claim", reason="改为理赔咨询")
            )
        )
        command = await orchestrator.route_node(
            {
                "messages": [
                    AIMessage(content="请补充具体问题。"),
                    HumanMessage(content="我取消转人工，自己查询理赔材料。"),
                ],
                "active_workflow": "human_handoff",
                "pending_handoff": None,
            },
            router=router,
        )

        self.assertEqual(command.goto, "claim")

    async def test_chitchat_filters_out_tool_calls_and_tool_messages(self):
        seen_inputs = []

        class FakeModel:
            async def astream(self, messages):
                seen_inputs.append(messages)
                yield AIMessageChunk(content="我们可以聊聊保险。")

        with patch.object(chitchat, "build_chat_model", return_value=FakeModel()):
            agent = chitchat.ChitchatAgent()

        result = await agent.handle_chitchat({
            "previous_workflow": "recommendation_plan",
            "messages": [
                HumanMessage(content="查方案"),
                AIMessage(
                    content="调用中",
                    tool_calls=[{"name": "find_insurance_plan", "args": {}, "id": "c1"}],
                ),
                ToolMessage(content="[]", tool_call_id="c1", name="find_insurance_plan"),
                AIMessage(content="暂无方案"),
                HumanMessage(content="今天天气真好"),
            ],
        })
        self.assertEqual(result["chitchat_count"], 1)
        sent = seen_inputs[0]
        self.assertEqual([m.content for m in sent[1:]], ["查方案", "暂无方案", "今天天气真好"])


if __name__ == "__main__":
    unittest.main()
