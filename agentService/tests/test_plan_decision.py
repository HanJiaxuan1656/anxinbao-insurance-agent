"""confirm_plan_node 三种决策分支的离线测试：approve / reject / discard。"""

import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from langchain_core.messages import AIMessage
from langgraph.types import Command

from app.agents import orchestrator


def pending_plan() -> dict:
    return {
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
    async def test_reject_returns_command_back_to_recommendation(self):
        state = {"pending_plan": pending_plan(), "retry_after_reject": None}
        with patch.object(orchestrator, "interrupt", return_value={
            "action": "reject",
            "reject_reason": "预算太高",
        }):
            result = await orchestrator.confirm_plan_node(state, runtime())

        self.assertIsInstance(result, Command)
        self.assertEqual(result.goto, "recommendation_plan")
        self.assertIsNone(result.update["pending_plan"])
        self.assertEqual(result.update["retry_after_reject"], 0)

    async def test_discard_ends_without_recommendation_or_new_draft(self):
        state = {"pending_plan": pending_plan(), "retry_after_reject": None}
        with patch.object(orchestrator, "interrupt", return_value={"action": "discard"}):
            result = await orchestrator.confirm_plan_node(state, runtime())

        self.assertIsInstance(result, dict)
        self.assertNotIsInstance(result, Command)
        self.assertIsNone(result["pending_plan"])
        self.assertIsNone(result["retry_after_reject"])
        self.assertTrue(any(isinstance(m, AIMessage) for m in result["messages"]))

    async def test_approve_still_saves_and_clears_draft(self):
        state = {"pending_plan": pending_plan(), "retry_after_reject": 0}

        @asynccontextmanager
        async def fake_session_factory():
            yield object()

        service = SimpleNamespace(create_plan=AsyncMock(return_value="plan-1"))
        with (
            patch.object(orchestrator, "interrupt", return_value={"action": "approve"}),
            patch.object(orchestrator, "AsyncSessionFactory", fake_session_factory),
            patch.object(orchestrator, "InsurancePlanService", return_value=service),
        ):
            result = await orchestrator.confirm_plan_node(state, runtime())

        self.assertIsInstance(result, dict)
        self.assertIsNone(result["pending_plan"])
        self.assertIsNone(result["retry_after_reject"])
        self.assertIn("plan-1", result["messages"][0].text)
        service.create_plan.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
