"""在编译后的父图上检查草稿校验与确认之间的实际路由。"""

import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.agents.orchestrator import init_insurance_orchestrator
from app.agents.schemas import InsuranceAgentContext, RouteResult
from app.agents.workflows import chitchat, claim, handoff, plan, routing
from app.infra.checkpointer import resolve_pending_interrupts
from app.modules.claim.service import ClaimService
from app.modules.insurance_plan.service import InsurancePlanService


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

    def build_graph(self, intent, kind, drafts, saver):
        remaining = iter(drafts)

        def generate_draft(state):
            draft = next(remaining, None)
            self.assertIsNotNone(draft, "子图生成草稿的次数超过预期")
            return {
                "pending_draft": {
                    "kind": kind,
                    "payload": draft,
                    "draft_id": None,
                }
            }

        with (
            patch.object(routing, "IntentRouter") as router,
            patch.object(chitchat, "init_chitchat_agent", return_value=lambda state: {}),
            patch.object(plan, "init_insurance_advisor", return_value=generate_draft),
            patch.object(claim, "init_claim_agent", return_value=generate_draft),
            patch.object(handoff, "init_human_handoff_agent", return_value=generate_draft),
        ):
            router.return_value.route = AsyncMock(return_value=RouteResult(intent=intent, reason="测试"))
            return init_insurance_orchestrator(saver)

    async def run_workflow(self, intent, kind, drafts):
        graph = self.build_graph(intent, kind, drafts, InMemorySaver())
        config = {"configurable": {"thread_id": str(uuid4())}}
        return await self.generate(graph, config)

    async def generate(self, graph, config):
        from contextlib import asynccontextmanager
        from app.agents.dependencies import agent_deps_scope

        @asynccontextmanager
        async def dummy_session():
            yield object()

        with (
            agent_deps_scope(session_factory=dummy_session),
            patch.object(
                InsurancePlanService, "validate_plan_products", side_effect=lambda data: data
            ),
            patch.object(
                ClaimService, "validate_claim_draft", side_effect=lambda user_id, data: data
            ),
        ):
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
        attempts = 3  # 首次尝试 + 两次重试
        for intent, kind, _ in self.workflows:
            with self.subTest(intent=intent):
                steps, state = await self.run_workflow(intent, kind, [{"invalid": True}] * attempts)
                self.assertEqual(steps, ["route"] + [intent, f"validate_{kind}"] * attempts)
                self.assertFalse(state.next)
                self.assertFalse(state.interrupts)

    async def test_retry_limits_are_independent_across_workflows(self):
        expected_attempts = {"plan": 1, "claim": 2, "handoff": 3}
        with patch.object(plan, "MAX_PLAN_RETRIES", 0), patch.object(claim, "MAX_CLAIM_RETRIES", 1):
            for intent, kind, _ in self.workflows:
                attempts = expected_attempts[kind]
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

    async def test_rebuilt_graph_resumes_only_confirmation_and_clears_cancelled_draft(self):
        for intent, kind, valid in self.workflows:
            with self.subTest(intent=intent):
                saver = InMemorySaver()
                original = self.build_graph(intent, kind, [valid], saver)
                config = {"configurable": {"thread_id": str(uuid4())}}
                _, pending = await self.generate(original, config)
                card = pending.interrupts[0].value
                draft_id = card["draft_id"]
                # 流结束时 ChatService 还会写入引用，产生一个指向同一确认节点的新检查点。
                sources = {"message-id": {"ref-001": {"content": "条款原文"}}}
                await original.aupdate_state(
                    config, Command(update={"additional_info": sources}, goto=pending.next)
                )

                # 模拟重启。新图没有可用草稿，误跑任何一次生成节点都会失败。
                graph = self.build_graph(intent, kind, [], saver)
                _, interrupts = await resolve_pending_interrupts(graph, config)
                self.assertEqual([item.value for item in interrupts], [card])
                steps = []
                async for update in graph.astream(
                    Command(resume={"action": "discard", "draft_id": draft_id}),
                    config,
                    context=InsuranceAgentContext(user_id=7),
                    stream_mode="updates",
                ):
                    steps.extend(update)
                self.assertEqual(steps, [f"confirm_{kind}"])
                finished = await graph.aget_state(config)
                self.assertFalse(finished.next)
                self.assertFalse(finished.interrupts)
                self.assertEqual(finished.values["additional_info"], sources)
                self.assertIsNone(finished.values["pending_draft"])
                self.assertIsNone(finished.values["retry_state"])

    async def test_direct_purchase_clears_all_draft_state_but_preserves_conversation(self):
        graph = self.build_graph("claim", "claim", [], InMemorySaver())
        stale = {
            "pending_draft": {"kind": "plan", "payload": {"old": True}, "draft_id": "p"},
            "retry_state": {"kind": "plan_rework", "count": 1, "hint": "retry"},
        }
        result = await graph.ainvoke(
            {
                **stale,
                "messages": [HumanMessage("帮我下单并支付")],
                "active_workflow": "claim",
                "additional_info": {"older-message": {"source": "条款"}},
            },
            {"configurable": {"thread_id": str(uuid4())}},
            context=InsuranceAgentContext(user_id=7),
        )
        for key in stale:
            self.assertIsNone(result[key], key)
        self.assertEqual(result["previous_workflow"], "claim")
        self.assertEqual(result["active_workflow"], "recommendation_plan")
        self.assertEqual(result["additional_info"]["older-message"], {"source": "条款"})
