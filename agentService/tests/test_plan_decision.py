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

from app.agents import chitchat
from app.agents.schemas import RouteResult
from app.agents.workflows import plan as plan_workflow
from app.agents.workflows import routing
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
    return SimpleNamespace(context=SimpleNamespace(user_id=7, thread_id=uuid4()))


class PlanDecisionTests(unittest.IsolatedAsyncioTestCase):
    async def test_reject_returns_command_back_to_recommendation(self):
        state = {"pending_plan": pending_plan(), "retry_after_reject": None}
        with patch.object(plan_workflow, "interrupt", return_value={
            "action": "reject",
            "reject_reason": "预算太高",
        }):
            result = await plan_workflow.confirm_plan_node(state, runtime())

        self.assertIsInstance(result, Command)
        self.assertEqual(result.goto, "recommendation_plan")
        self.assertIsNone(result.update["pending_plan"])
        self.assertEqual(result.update["retry_after_reject"], 0)

    async def test_discard_ends_without_recommendation_or_new_draft(self):
        state = {"pending_plan": pending_plan(), "retry_after_reject": None}
        with patch.object(plan_workflow, "interrupt", return_value={"action": "discard"}):
            result = await plan_workflow.confirm_plan_node(state, runtime())

        self.assertIsInstance(result, dict)
        self.assertNotIsInstance(result, Command)
        self.assertIsNone(result["pending_plan"])
        self.assertIsNone(result["retry_after_reject"])
        self.assertTrue(any(isinstance(m, AIMessage) for m in result["messages"]))

    async def test_approve_still_saves_and_clears_draft(self):
        draft_id, thread_id = uuid4(), uuid4()
        state = {
            "pending_plan": pending_plan(), "pending_draft_id": str(draft_id), "retry_after_reject": 0,
        }

        @asynccontextmanager
        async def fake_session_factory():
            yield object()

        service = SimpleNamespace(create_or_get_plan_from_draft=AsyncMock(return_value="plan-1"))
        with (
            patch.object(plan_workflow, "interrupt", return_value={"action": "approve"}),
            patch.object(plan_workflow, "AsyncSessionFactory", fake_session_factory),
            patch.object(plan_workflow, "InsurancePlanService", return_value=service),
        ):
            result = await plan_workflow.confirm_plan_node(
                state, SimpleNamespace(context=SimpleNamespace(user_id=7)),
                config={"configurable": {"thread_id": str(thread_id)}},
            )

        self.assertIsInstance(result, dict)
        self.assertIsNone(result["pending_plan"])
        self.assertIsNone(result["pending_draft_id"])
        self.assertIsNone(result["retry_after_reject"])
        self.assertIn("plan-1", result["messages"][0].text)
        args = service.create_or_get_plan_from_draft.await_args.kwargs
        self.assertEqual(
            (args["user_id"], args["thread_id"], args["draft_id"]), (7, thread_id, draft_id)
        )

    async def test_approve_requires_valid_server_side_thread_and_draft_ids(self):
        for thread_id, draft_id in ((None, str(uuid4())), (uuid4(), None), (uuid4(), "bad-id")):
            with self.subTest(thread_id=thread_id, draft_id=draft_id):
                ctx = SimpleNamespace(context=SimpleNamespace(user_id=7, thread_id=thread_id))
                state = {"pending_plan": pending_plan(), "pending_draft_id": draft_id}
                with (
                    patch.object(
                        plan_workflow, "interrupt", return_value={"action": "approve", "draft_id": str(uuid4())}
                    ),
                    patch.object(
                        plan_workflow, "AsyncSessionFactory", side_effect=AssertionError("标识异常不能写库")
                    ),
                ):
                    result = await plan_workflow.confirm_plan_node(state, ctx)
                self.assertIsNone(result["pending_plan"])
                self.assertIsNone(result["pending_draft_id"])
                self.assertIn("重新", result["messages"][0].text)

    async def test_approve_does_not_emit_plan_items_to_frontend(self):
        state = {"pending_plan": pending_plan(), "pending_draft_id": str(uuid4())}
        plan_id = uuid4()

        @asynccontextmanager
        async def fake_session_factory():
            yield object()

        service = SimpleNamespace(create_or_get_plan_from_draft=AsyncMock(return_value=plan_id))
        with (
            patch.object(plan_workflow, "interrupt", return_value={"action": "approve"}),
            patch.object(plan_workflow, "AsyncSessionFactory", fake_session_factory),
            patch.object(plan_workflow, "InsurancePlanService", return_value=service),
        ):
            result = await plan_workflow.confirm_plan_node(state, runtime())

        self.assertIn(str(plan_id), result["messages"][0].text)
        service.create_or_get_plan_from_draft.assert_awaited_once()
        # 保存成功只回文本，不再向前端推送方案产品卡片，也不再额外查询方案。
        self.assertFalse(hasattr(service, "get_plan"))

    async def test_approve_invalid_products_returns_fallback_message_when_retry_exhausted(self):
        state = {
            "pending_plan": pending_plan(),
            "pending_draft_id": str(uuid4()),
            "retry_after_reject": plan_workflow.MAX_PLAN_RETRIES,
        }

        @asynccontextmanager
        async def fake_session_factory():
            yield object()

        service = SimpleNamespace(
            create_or_get_plan_from_draft=AsyncMock(side_effect=InvalidPlanProductsError("产品已下架"))
        )
        with (
            patch.object(plan_workflow, "interrupt", return_value={"action": "approve"}),
            patch.object(plan_workflow, "AsyncSessionFactory", fake_session_factory),
            patch.object(plan_workflow, "InsurancePlanService", return_value=service),
        ):
            result = await plan_workflow.confirm_plan_node(state, runtime())

        self.assertIsInstance(result, dict)
        self.assertIsNone(result["pending_plan"])
        self.assertIsNone(result["retry_after_reject"])
        self.assertIn("保存方案失败", result["messages"][0].text)

    async def test_route_node_clears_stale_pending_plan_for_both_rule_and_llm_routes(self):
        rule_router = SimpleNamespace(route=AsyncMock(return_value="您好，请问需要什么帮助？"))
        rule_cmd = await routing.route_node(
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
        llm_cmd = await routing.route_node(
            {
                "messages": [HumanMessage(content="达尔文12号等待期多久")],
                "active_workflow": "recommendation_plan",
                "pending_plan": pending_plan(),
            },
            router=llm_router,
        )
        self.assertIn("pending_plan", llm_cmd.update)
        self.assertIsNone(llm_cmd.update["pending_plan"])

    async def test_direct_purchase_request_routes_to_guidance_without_plan_card(self):
        router = SimpleNamespace(route=AsyncMock())
        command = await routing.route_node(
            {
                "messages": [
                    AIMessage(content="方案已保存，当前状态为未投保。"),
                    HumanMessage(content="我要投保刚才这个方案"),
                ],
                "active_workflow": "recommendation_plan",
                "pending_plan": pending_plan(),
            },
            router=router,
        )

        self.assertEqual(command.goto, "purchase_guidance")
        self.assertIsNone(command.update["pending_plan"])
        router.route.assert_not_awaited()

    async def test_purchase_wording_is_not_treated_as_plan_generation(self):
        self.assertTrue(routing._is_direct_purchase_request("我要投保刚才这个方案"))
        self.assertTrue(routing._is_direct_purchase_request("帮我下单并支付"))
        self.assertFalse(routing._is_direct_purchase_request("给我出一份可以直接投保的方案"))
        self.assertFalse(routing._is_direct_purchase_request("确认保存方案"))
        self.assertFalse(routing._is_direct_purchase_request("投保年龄范围是多少"))

    async def test_purchase_filter_keeps_questions_and_negations_in_the_advisor(self):
        for text in (
            "我要投保这款产品，需要哪些资料？", "帮我确认投保人信息", "我要投保的年龄要求是什么",
            "别帮我下单并支付", "我想投保但还没决定，能帮我比较一下吗？", "我要直接投保的方案说明",
            "我想投保，先给我生成一份方案", "我要投保吗？", "我想知道能否直接投保",
            "帮我确认支付成功了吗？", "请帮我出一份可以直接投保的方案", "我想投保额高的产品",
        ):
            with self.subTest(text=text):
                self.assertFalse(routing._is_direct_purchase_request(text))
        for text in ("我要投保", "请帮我下单并支付。", "确认支付，帮我出单", "我想直接投保这个方案！", "帮我付款", "请立即投保"):
            with self.subTest(text=text):
                self.assertTrue(routing._is_direct_purchase_request(text))

    async def test_purchase_guidance_does_not_claim_saved_plan_is_purchased(self):
        result = await routing.purchase_guidance_node({})
        answer = result["messages"][0].text
        self.assertIn("不能代你投保", answer)
        self.assertIn("保存方案不等于投保", answer)
        self.assertNotIn("确认投保", answer)

    async def test_unsafe_draft_wording_is_replaced_by_message_id_only_for_this_turn(self):
        @asynccontextmanager
        async def fake_session_factory():
            yield object()

        service = SimpleNamespace(validate_plan_products=AsyncMock(side_effect=lambda plan: plan))
        with (
            patch.object(plan_workflow, "AsyncSessionFactory", fake_session_factory),
            patch.object(plan_workflow, "InsurancePlanService", return_value=service),
        ):
            for text in ("方案草稿已生成，请在方案卡片中**确认投保**。", "已为您完成支付。", "请点击立即付款", "保单已生效。"):
                with self.subTest(text=text):
                    state = {"pending_plan": pending_plan(), "messages": [
                        HumanMessage("保存方案"), AIMessage(id="current", content=text),
                    ]}
                    result = await plan_workflow.validate_plan_node(state)
                    message = result.update["messages"][0]
                    self.assertEqual(message.id, "current")
                    self.assertIn("确认保存方案", message.text)
                    self.assertNotIn(text, message.text)
            for text in ("请确认投保人信息后保存。", "确认保存后，请在保险公司页面办理投保。", "保存方案不等于投保。",
                         "仅保存，不是确认投保。", "确认保存方案不会立即投保。", "请勿点击确认投保。",
                         "这里不代表保单已生效。", "请确认保存，保存后可在保险公司页面点击确认投保。"):
                state = {"pending_plan": pending_plan(), "messages": [
                    AIMessage(id="stale", content="请确认投保"), HumanMessage("生成方案"), AIMessage(id="ok", content=text),
                ]}
                result = await plan_workflow.validate_plan_node(state)
                self.assertNotIn("messages", result.update)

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

        with patch.object(plan_workflow, "interrupt", side_effect=fake_interrupt):
            result = await plan_workflow.confirm_plan_node(state, runtime())

        self.assertEqual(seen_interrupt_payload["draft_id"], "draft-xyz")
        self.assertIsNone(result["pending_draft_id"])

        filtered = chitchat._plain_dialogue_messages([
            HumanMessage(content="用户真实问题"),
            HumanMessage(content="内部重试提示", additional_kwargs={"internal_instruction": True}),
            AIMessage(content="助手回答"),
        ])
        self.assertEqual([m.content for m in filtered], ["用户真实问题", "助手回答"])

        retry_cmd = await plan_workflow.retry_recommendation_node({"retry_after_reject": 0})
        self.assertTrue(retry_cmd.update["messages"][0].additional_kwargs.get("internal_instruction"))
        self.assertEqual(retry_cmd.update["retry_after_reject"], 1)

    def test_rework_never_uses_the_ordinary_missing_draft_budget(self):
        from langgraph.graph import END

        for attempts in (2, 5):
            with self.subTest(attempts=attempts):
                state = {
                    "messages": [HumanMessage("换个方案"), AIMessage("已生成方案草稿。")],
                    "retry_after_reject": attempts,
                    "retry_unissued_plan_count": None,
                }
                self.assertEqual(plan_workflow.route_after_recommendation(state), END)
                state["pending_plan"] = pending_plan()
                self.assertEqual(plan_workflow.route_after_recommendation(state), "validate_plan")

    async def test_resuming_queued_retry_checks_the_budget_before_invoking_the_advisor(self):
        from langgraph.graph import END

        for counters in (
            {"retry_after_reject": 2},
            {"retry_after_reject": 5},
            {"retry_unissued_plan_count": 1},
        ):
            with self.subTest(counters=counters):
                state = {
                    **counters,
                    "messages": [HumanMessage("生成方案"), AIMessage("已生成方案草稿。", id="old-reply")],
                }
                result = await plan_workflow.retry_recommendation_node(state)
                self.assertEqual(result.goto, END)
                self.assertIsNone(result.update["retry_after_reject"])
                self.assertIsNone(result.update["retry_unissued_plan_count"])
                self.assertEqual(result.update["messages"][-1].id, "old-reply")
                self.assertIn("未保存", result.update["messages"][-1].text)

                # 正好在最后一次生成了草稿，仍应先核验，不能把它当作失败清掉。
                state["pending_plan"] = pending_plan()
                result = await plan_workflow.retry_recommendation_node(state)
                self.assertEqual(result.goto, "validate_plan")

    async def test_unissued_plan_draft_detection_and_retry_routing(self):
        from langgraph.graph import END

        # 误报“已生成方案草稿/请在方案卡片确认”但没有 pending_plan 时触发补调
        false_claim = (
            "已按您的条件（23岁、有社保、1-4类职业）完成保费试算，并据此生成方案草稿提交确认。\n"
            "合计约 281.67元/年。请在方案卡片确认，确认后保存。"
        )
        self.assertEqual(
            plan_workflow.route_after_recommendation(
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

        # 超过 MAX_UNISSUED_PLAN_RETRIES 后停止重试，避免死循环
        self.assertEqual(
            plan_workflow.route_after_recommendation(
                {
                    "pending_plan": None,
                    "retry_after_reject": None,
                    "retry_unissued_plan_count": plan_workflow.MAX_UNISSUED_PLAN_RETRIES,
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
                plan_workflow.route_after_recommendation(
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
            plan_workflow.route_after_recommendation(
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

        unissued_cmd = await plan_workflow.retry_recommendation_node(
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
