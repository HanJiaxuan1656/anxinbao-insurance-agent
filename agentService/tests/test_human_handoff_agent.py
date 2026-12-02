"""Offline handoff collection and server-owned draft tests."""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import UUID

from langchain.tools import ToolRuntime
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from app.agents import insurance_advisor, orchestrator, tools
from app.agents.schemas import InsuranceAgentContext, InsuranceAgentState


class HandoffDraftTests(unittest.IsolatedAsyncioTestCase):
    async def test_prepare_creates_unique_server_draft_without_database_write(self):
        runtime = ToolRuntime(
            state={}, context=InsuranceAgentContext(user_id=7), config={},
            stream_writer=lambda _: None, tool_call_id="handoff-1", store=None,
        )
        with patch.object(tools, "AsyncSessionFactory", side_effect=AssertionError("draft must not write")):
            result = await tools.prepare_handoff_ticket.coroutine(
                request={"category": "投诉", "reason": "需要人工协助",
                         "contact_phone": "13812345678"}, runtime=runtime,
            )
            second = await tools.prepare_handoff_ticket.coroutine(
                request={"category": "投诉", "reason": "需要人工协助",
                         "contact_phone": "13812345678"}, runtime=runtime,
            )
        draft = result.update["pending_handoff"]
        self.assertEqual(draft["reason"], "需要人工协助")
        self.assertEqual(UUID(draft["_draft_id"]).hex, draft["_draft_id"])
        self.assertNotEqual(draft["_draft_id"], second.update["pending_handoff"]["_draft_id"])
        self.assertNotIn("user_id", draft)
        self.assertNotIn("status", draft)
        self.assertIsInstance(result.update["messages"][0], ToolMessage)

    async def test_llm_cannot_supply_identity_or_status(self):
        tool = tools.prepare_handoff_ticket
        for field in ("thread_id", "draft_id", "_draft_id", "user_id", "status"):
            with self.subTest(field=field):
                result = await tool.ainvoke({
                    "type": "tool_call", "name": tool.name, "id": "bad-draft",
                    "args": {"request": {"category": "投诉", "reason": "需要人工",
                                             "contact_phone": "13812345678", field: "forged"}},
                })
                self.assertIsInstance(result, ToolMessage)
                self.assertEqual(result.status, "error")

    async def test_llm_cannot_create_handoff_draft_without_callback_phone(self):
        tool = tools.prepare_handoff_ticket
        result = await tool.ainvoke({
            "type": "tool_call", "name": tool.name, "id": "missing-phone",
            "args": {"request": {"category": "投诉", "reason": "需要人工协助"}},
        })

        self.assertIsInstance(result, ToolMessage)
        self.assertEqual(result.status, "error")

    async def test_prepared_draft_survives_collection_subgraph_boundary(self):
        from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel

        class ToolModel(FakeMessagesListChatModel):
            def bind_tools(self, tools, **kwargs):
                return self

        model = ToolModel(responses=[
            AIMessage("请提供转人工的具体问题和可回拨联系电话。"),
            AIMessage("", tool_calls=[{"name": "prepare_handoff_ticket", "id": "draft",
                "args": {"request": {"category": "投诉", "reason": "需要投诉协助",
                                      "contact_phone": "13812345678"}}}]),
            AIMessage("工单草稿已提交确认。"),
        ])
        with patch.object(insurance_advisor, "build_chat_model", return_value=model):
            collector = insurance_advisor.init_human_handoff_agent()
        builder = StateGraph(InsuranceAgentState, context_schema=InsuranceAgentContext)
        builder.add_node("human_handoff", collector)
        builder.add_node("confirm_handoff", orchestrator.confirm_handoff_node)
        builder.add_edge(START, "human_handoff")
        builder.add_conditional_edges("human_handoff", orchestrator.route_after_handoff)
        builder.add_edge("confirm_handoff", END)
        graph = builder.compile(checkpointer=InMemorySaver())
        config = {"configurable": {"thread_id": "00000000-0000-0000-0000-000000000001"}}
        context = InsuranceAgentContext(user_id=7)
        first = await graph.ainvoke({"messages": [HumanMessage("转人工")]}, config, context=context)
        self.assertFalse(first.get("pending_handoff"))
        second = await graph.ainvoke({"messages": [HumanMessage("我要投诉，电话13812345678")]}, config, context=context)
        self.assertEqual(second["pending_handoff"]["reason"], "需要投诉协助")
        snapshot = await graph.aget_state(config)
        self.assertEqual(snapshot.interrupts[0].value["type"], "human_handoff_confirmation")
        self.assertEqual(snapshot.interrupts[0].value["ticket"]["contact_phone"], "138****5678")

    async def test_new_route_clears_previous_handoff_draft(self):
        router = SimpleNamespace(route=AsyncMock(return_value="你好"))
        result = await orchestrator.route_node({
            "messages": [HumanMessage("你好")], "pending_handoff": {"_draft_id": "a" * 32},
        }, router=router)
        self.assertIn("pending_handoff", result.update)
        self.assertIsNone(result.update["pending_handoff"])
