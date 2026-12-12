"""confirm_plan_node 三种决策分支的离线测试：approve / reject / discard。"""

from contextlib import asynccontextmanager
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

    async def test_approve_does_not_emit_plan_items_to_frontend(self):
        state = {"pending_plan": pending_plan(), "retry_after_reject": None}
        plan_id = uuid4()

        @asynccontextmanager
        async def fake_session_factory():
            yield object()

        service = SimpleNamespace(create_plan=AsyncMock(return_value=plan_id))
        with (
            patch.object(orchestrator, "interrupt", return_value={"action": "approve"}),
            patch.object(orchestrator, "AsyncSessionFactory", fake_session_factory),
            patch.object(orchestrator, "InsurancePlanService", return_value=service),
        ):
            result = await orchestrator.confirm_plan_node(state, runtime())

        self.assertIn(str(plan_id), result["messages"][0].text)
        service.create_plan.assert_awaited_once()
        # 保存成功只回文本，不再向前端推送方案产品卡片，也不再额外查询方案。
        self.assertFalse(hasattr(service, "get_plan"))

    async def test_approve_invalid_products_returns_fallback_message_when_retry_exhausted(self):
        state = {
            "pending_plan": pending_plan(),
            "retry_after_reject": orchestrator.MAX_REJECT_RETRY,
        }

        @asynccontextmanager
        async def fake_session_factory():
            yield object()

        service = SimpleNamespace(
            create_plan=AsyncMock(side_effect=InvalidPlanProductsError("产品已下架"))
        )
        with (
            patch.object(orchestrator, "interrupt", return_value={"action": "approve"}),
            patch.object(orchestrator, "AsyncSessionFactory", fake_session_factory),
            patch.object(orchestrator, "InsurancePlanService", return_value=service),
        ):
            result = await orchestrator.confirm_plan_node(state, runtime())

        self.assertIsInstance(result, dict)
        self.assertIsNone(result["pending_plan"])
        self.assertIsNone(result["retry_after_reject"])
        self.assertIn("保存方案失败", result["messages"][0].text)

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

    async def test_confirm_plan_includes_draft_id_and_chitchat_filters_internal_instructions(self):
        state = {"pending_plan": pending_plan(), "pending_draft_id": "draft-xyz", "retry_after_reject": None}
        seen_interrupt_payload = {}

        def fake_interrupt(payload):
            seen_interrupt_payload.update(payload)
            return {"action": "discard"}

        with patch.object(orchestrator, "interrupt", side_effect=fake_interrupt):
            result = await orchestrator.confirm_plan_node(state, runtime())

        self.assertEqual(seen_interrupt_payload["draft_id"], "draft-xyz")
        self.assertIsNone(result["pending_draft_id"])

        filtered = chitchat._plain_dialogue_messages([
            HumanMessage(content="用户真实问题"),
            HumanMessage(content="内部重试提示", additional_kwargs={"internal_instruction": True}),
            AIMessage(content="助手回答"),
        ])
        self.assertEqual([m.content for m in filtered], ["用户真实问题", "助手回答"])

        retry_cmd = await orchestrator.retry_recommendation_node({"retry_after_reject": 0})
        self.assertTrue(retry_cmd.update["messages"][0].additional_kwargs.get("internal_instruction"))
        self.assertEqual(retry_cmd.update["retry_after_reject"], 1)

    async def test_unissued_plan_draft_detection_and_retry_routing(self):
        from langgraph.graph import END

        # 误报“已生成方案草稿/请在方案卡片确认”但没有 pending_plan 时触发补调
        false_claim = (
            "已按您的条件（23岁、有社保、1-4类职业）完成保费试算，并据此生成方案草稿提交确认。\n"
            "合计约 281.67元/年。请在方案卡片确认，确认后保存。"
        )
        self.assertEqual(
            orchestrator.route_after_recommendation(
                {
                    "pending_plan": None,
                    "retry_after_reject": None,
                    "retry_unissued_plan_count": None,
                    "messages": [
                        HumanMessage(content="需要"),
                        AIMessage(content=false_claim),
                    ],
                }
            ),
            "retry_recommendation",
        )

        # 超过 MAX_UNISSUED_PLAN_RETRY 后停止重试，避免死循环
        self.assertEqual(
            orchestrator.route_after_recommendation(
                {
                    "pending_plan": None,
                    "retry_after_reject": None,
                    "retry_unissued_plan_count": orchestrator.MAX_UNISSUED_PLAN_RETRY,
                    "messages": [
                        HumanMessage(content="需要"),
                        AIMessage(content=false_claim),
                    ],
                }
            ),
            END,
        )

        # 正常追问、提供方案建议、或明确暂不生成/报错时不误触发
        for normal_text in (
            "需要我把这款产品和其他搭配整理成一份方案供你确认保存吗？",
            "如果您确定这几款，我可以为您生成方案草稿，是否需要？",
            "已取消本次方案草稿，未保存。",
            "方案草稿核对失败：产品已下架。",
        ):
            self.assertEqual(
                orchestrator.route_after_recommendation(
                    {
                        "pending_plan": None,
                        "retry_after_reject": None,
                        "retry_unissued_plan_count": None,
                        "messages": [
                            HumanMessage(content="看看医疗险"),
                            AIMessage(content=normal_text),
                        ],
                    }
                ),
                END,
                msg=f"不应误触发重试: {normal_text}",
            )

        # 仅查看当前轮次（最新真实用户消息之后）的 AI 回复，不被旧轮次误导
        self.assertEqual(
            orchestrator.route_after_recommendation(
                {
                    "pending_plan": None,
                    "retry_after_reject": None,
                    "retry_unissued_plan_count": None,
                    "messages": [
                        HumanMessage(content="生成方案"),
                        AIMessage(content=false_claim),
                        HumanMessage(content="还是先再聊聊"),
                        AIMessage(content="好的，您还有哪些疑问？"),
                    ],
                }
            ),
            END,
        )

        unissued_cmd = await orchestrator.retry_recommendation_node(
            {"retry_after_reject": None, "retry_unissued_plan_count": None}
        )
        self.assertEqual(unissued_cmd.goto, "recommendation_plan")
        self.assertEqual(unissued_cmd.update["retry_unissued_plan_count"], 1)
        self.assertNotIn("retry_after_reject", unissued_cmd.update)
        self.assertIn("save_insurance_plan", unissued_cmd.update["messages"][0].content)
        self.assertTrue(
            unissued_cmd.update["messages"][0].additional_kwargs.get("internal_instruction")
        )


if __name__ == "__main__":
    unittest.main()
