"""Offline checks for bounded model inputs and intact checkpoint history."""

import unittest
from contextlib import asynccontextmanager, contextmanager
from types import SimpleNamespace
from unittest.mock import patch

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from pydantic import Field

from app.agents import chitchat, insurance_advisor, orchestrator
from app.agents.schemas import InsuranceAgentContext, InsuranceAgentState
from app.core.config import settings
from app.core.exceptions import ApplicationError


class RecordingModel(FakeMessagesListChatModel):
    seen_messages: list[list[BaseMessage]] = Field(default_factory=list)

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.seen_messages.append(list(messages))
        return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)


@contextmanager
def context_settings(**overrides):
    values = {
        **settings.llm.model_dump(),
        "chitchat_context_tokens": 400,
        "chitchat_context_turns": 2,
        # The real advisor now exposes sourced-fact and claim contracts. Use
        # its production-sized input budget while still dropping huge old tools.
        "advisor_context_tokens": 32_768,
        "advisor_tool_history_turns": 1,
        "handoff_context_tokens": 8_000,
        "context_chars_per_token": 1.0,
        **overrides,
    }
    with patch.object(settings, "llm", SimpleNamespace(**values)):
        yield


def tool_round(user, tool_name, result, call_id):
    return [
        HumanMessage(user),
        AIMessage("", tool_calls=[{"name": tool_name, "args": {}, "id": call_id}]),
        ToolMessage(result, name=tool_name, tool_call_id=call_id),
        AIMessage("已处理这一轮。"),
    ]


class ModelContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_internal_retry_cannot_make_the_active_tool_chain_disposable(self):
        from app.agents.context_window import build_advisor_messages, ContextBudgetExceededError

        retry = await orchestrator.retry_recommendation_node({"retry_after_reject": 0})
        history = tool_round("预算改为3000元，并增加重疾险", "query_candidate_products", "本轮结果" * 1000, "active-call")
        history.extend(retry.update["messages"])
        with self.assertRaises(ContextBudgetExceededError):
            build_advisor_messages(history, max_tokens=500, recent_tool_turns=1)

    async def test_profile_survives_branch_switch_and_graph_rebuild_without_requery(self):
        profile_payload = {"profiles": [{"insured_profile": {"age": 62, "relationship": "父亲"}}], "has_profile": True}
        queries = []
        saver = InMemorySaver()
        first_model = RecordingModel(responses=[AIMessage("先补充保障需求。")])
        second_model = RecordingModel(responses=[AIMessage("继续为父亲推荐。")])
        casual_model = RecordingModel(responses=[AIMessage("可以聊一会儿。")])

        @asynccontextmanager
        async def sessions():
            yield object()

        async def profile(user_id):
            queries.append(user_id)
            return profile_payload

        def build_parent(model):
            with (
                patch.object(insurance_advisor, "build_chat_model", return_value=model),
                patch.object(chitchat, "build_chat_model", return_value=casual_model),
            ):
                advisor = insurance_advisor.init_insurance_advisor()
                casual = chitchat.init_chitchat_agent()
            builder = StateGraph(InsuranceAgentState, context_schema=InsuranceAgentContext)
            builder.add_node("advisor", advisor)
            builder.add_node("casual", casual)
            builder.add_conditional_edges(START, lambda state: "casual" if state["messages"][-1].content == "casual" else "advisor")
            builder.add_edge("advisor", END)
            builder.add_edge("casual", END)
            return builder.compile(checkpointer=saver)

        with (
            context_settings(),
            patch("app.agents.middleware.AsyncSessionFactory", sessions),
            patch("app.agents.middleware.InsurancePlanService", return_value=SimpleNamespace(find_personal_profile=profile)),
        ):
            config = {"configurable": {"thread_id": "profile-across-branches"}}
            context = InsuranceAgentContext(user_id=7)
            graph = build_parent(first_model)
            refs = {"existing-answer": {"ref-1": {"content": "原始条款"}}}
            await graph.ainvoke({"messages": [HumanMessage("给父亲买，预算3000")], "additional_info": refs}, config, context=context)
            old_round = tool_round("先看看条款", "query_product_clause", "条款" * 10_000, "big-old-clause")
            old_round.append(HumanMessage("casual"))
            await graph.ainvoke({"messages": old_round}, config, context=context)
            before = await graph.aget_state(config)
            original_ids = [m.id for m in before.values["messages"]]
            graph = build_parent(second_model)
            await graph.ainvoke({"messages": [HumanMessage("继续推荐")]}, config, context=context)
            after = await graph.aget_state(config)
        sent = second_model.seen_messages[0]
        self.assertEqual(queries, [7])
        self.assertTrue(any(isinstance(m, ToolMessage) and '"age": 62' in m.text for m in sent))
        self.assertFalse(any(isinstance(m, ToolMessage) and m.tool_call_id == "big-old-clause" for m in sent))
        self.assertEqual(after.values["additional_info"], refs)
        self.assertEqual([m.id for m in after.values["messages"][:len(original_ids)]], original_ids)
        self.assertTrue(any(isinstance(m, ToolMessage) and m.tool_call_id == "big-old-clause" for m in after.values["messages"]))

    async def test_chitchat_bounds_input_without_deleting_checkpoint_messages(self):
        model = RecordingModel(responses=[AIMessage("可以聊一会儿。")])
        history = tool_round("旧问题" + "旧" * 1000, "query_product_clause", "旧条款", "old-call")
        history += [HumanMessage("最近的问题"), AIMessage("最近的回答"), HumanMessage("聊个轻松话题")]
        with context_settings(), patch.object(chitchat, "build_chat_model", return_value=model):
            graph = chitchat.ChitchatAgent().build()
            builder = StateGraph(InsuranceAgentState)
            builder.add_node("chitchat", graph)
            builder.add_edge(START, "chitchat")
            builder.add_edge("chitchat", END)
            parent = builder.compile(checkpointer=InMemorySaver())
            config = {"configurable": {"thread_id": "bounded-chat"}}
            result = await parent.ainvoke({"messages": history}, config)
            snapshot = await parent.aget_state(config)
        sent = model.seen_messages[0]
        self.assertNotIn(history[0].content, [m.content for m in sent])
        self.assertIn("聊个轻松话题", [m.content for m in sent])
        self.assertFalse(any(isinstance(m, ToolMessage) or getattr(m, "tool_calls", []) for m in sent))
        self.assertEqual(len(result["messages"]), len(history) + 1)
        self.assertEqual([m.content for m in snapshot.values["messages"][:-1]], [m.content for m in history])

    async def test_oversized_current_message_stops_before_calling_chitchat_model(self):
        model = RecordingModel(responses=[AIMessage("should not run")])
        with context_settings(), patch.object(chitchat, "build_chat_model", return_value=model):
            agent = chitchat.ChitchatAgent()
            with self.assertRaises(ApplicationError) as caught:
                await agent.handle_chitchat({"messages": [HumanMessage("长" * 2000)]})
        self.assertEqual(caught.exception.code, "CHAT_CONTEXT_TOO_LARGE")
        self.assertEqual(model.seen_messages, [])

    async def test_advisor_removes_old_tool_payload_but_preserves_user_needs_and_full_history(self):
        model = RecordingModel(responses=[AIMessage("继续按预算推荐。")])
        history = tool_round("给父亲买保险，预算3000元", "query_product_clause", "旧" * 20_000, "old-clause")
        history.append(HumanMessage("继续推荐"))
        queries = []

        @asynccontextmanager
        async def sessions():
            yield object()

        async def profile(user_id):
            queries.append(user_id)
            return {"profiles": [], "has_profile": False}

        with (
            context_settings(),
            patch.object(insurance_advisor, "build_chat_model", return_value=model),
            patch("app.agents.middleware.AsyncSessionFactory", sessions),
            patch("app.agents.middleware.InsurancePlanService", return_value=SimpleNamespace(find_personal_profile=profile)),
        ):
            advisor = insurance_advisor.init_insurance_advisor()
            builder = StateGraph(InsuranceAgentState, context_schema=InsuranceAgentContext)
            builder.add_node("recommendation_plan", advisor)
            builder.add_edge(START, "recommendation_plan")
            builder.add_edge("recommendation_plan", END)
            parent = builder.compile(checkpointer=InMemorySaver())
            config = {"configurable": {"thread_id": "bounded-advisor"}}
            result = await parent.ainvoke({"messages": history}, config, context=InsuranceAgentContext(user_id=7))
            snapshot = await parent.aget_state(config)
        sent = model.seen_messages[0]
        self.assertFalse(any(isinstance(m, ToolMessage) and m.tool_call_id == "old-clause" for m in sent))
        self.assertIn("给父亲买保险，预算3000元", [m.content for m in sent])
        self.assertTrue(any(isinstance(m, ToolMessage) and m.name == "find_personal_profile" for m in sent))
        self.assertEqual(queries, [7])
        self.assertTrue(any(isinstance(m, ToolMessage) and m.tool_call_id == "old-clause" for m in snapshot.values["messages"]))
        self.assertEqual(len(result["messages"]), len(history) + 3)


if __name__ == "__main__":
    unittest.main()
