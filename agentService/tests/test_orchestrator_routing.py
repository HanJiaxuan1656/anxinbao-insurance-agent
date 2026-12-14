"""在编译后的父图上检查草稿校验与确认之间的实际路由。"""

import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.agents import orchestrator
from app.agents.schemas import InsuranceAgentContext, RouteResult


class ValidationRoutingTests(unittest.IsolatedAsyncioTestCase):
    workflows = (
        ("recommendation_plan", "plan", {
            "plan_name": "医疗保障",
            "items": [{"product_id": 1, "product_name": "产品A", "category": "medical"}],
        }),
        ("claim", "claim", {"policy_id": str(uuid4()), "description": "住院治疗"}),
        ("human_handoff", "handoff", {
            "category": "理赔咨询", "reason": "想确认理赔材料",
            "contact_name": "张三", "contact_phone": "13800138000",
        }),
    )

    async def run_workflow(self, intent, kind, drafts):
        remaining = iter(drafts)

        def generate_draft(state):
            draft = next(remaining, None)
            self.assertIsNotNone(draft, "子图生成草稿的次数超过预期")
            return {f"pending_{kind}": draft}

        with (
            patch.object(orchestrator, "IntentRouter") as router,
            patch.object(orchestrator, "init_chitchat_agent", return_value=lambda state: {}),
            patch.object(orchestrator, "init_insurance_advisor", return_value=generate_draft),
            patch.object(orchestrator, "init_claim_agent", return_value=generate_draft),
            patch.object(orchestrator, "init_human_handoff_agent", return_value=generate_draft),
            patch.object(orchestrator, "AsyncSessionFactory"),
            patch.object(
                orchestrator.InsurancePlanService, "validate_plan_products", side_effect=lambda plan: plan
            ),
            patch.object(
                orchestrator.ClaimService, "validate_claim_draft", side_effect=lambda user_id, data: data
            ),
        ):
            router.return_value.route = AsyncMock(return_value=RouteResult(intent=intent, reason="测试"))
            graph = orchestrator.init_insurance_orchestrator(InMemorySaver())
            config = {"configurable": {"thread_id": str(uuid4())}}
            steps = []
            async for update in graph.astream(
                {"messages": [HumanMessage("生成草稿")]},
                config,
                context=InsuranceAgentContext(user_id=7),
                stream_mode="updates",
            ):
                steps.extend(update)
            return steps, await graph.aget_state(config)

    async def test_invalid_drafts_retry_then_stop_without_confirmation(self):
        attempts = orchestrator.MAX_REJECT_RETRY + 1
        for intent, kind, _ in self.workflows:
            with self.subTest(intent=intent):
                steps, state = await self.run_workflow(intent, kind, [{"invalid": True}] * attempts)
                self.assertEqual(steps, ["route"] + [intent, f"validate_{kind}"] * attempts)
                self.assertFalse(state.next)
                self.assertFalse(state.interrupts)

    async def test_only_corrected_draft_reaches_confirmation(self):
        for intent, kind, valid in self.workflows:
            with self.subTest(intent=intent):
                steps, state = await self.run_workflow(intent, kind, [{"invalid": True}, valid])
                self.assertEqual(steps, ["route"] + [intent, f"validate_{kind}"] * 2 + ["__interrupt__"])
                self.assertEqual(state.next, (f"confirm_{kind}",))
                self.assertEqual(len(state.interrupts), 1)
                self.assertEqual(state.interrupts[0].value["interrupt_type"], f"{kind}_confirm")
                self.assertTrue(state.interrupts[0].value["draft_id"])
