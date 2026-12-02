"""Offline specialist isolation, structured contracts, and execution budgets."""

import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from langchain.agents.middleware.tool_call_limit import ToolCallLimitExceededError
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langchain_core.messages.utils import count_tokens_approximately
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph
from pydantic import Field

from app.agents import specialists
from app.agents.contracts import ResearchResult, ReviewReport
from app.core.config import settings
from app.core.exceptions import ApplicationError


class RecordingModel(FakeMessagesListChatModel):
    seen_messages: list[list[BaseMessage]] = Field(default_factory=list)
    bound_tools: list[list[Any]] = Field(default_factory=list)

    def bind_tools(self, tools, **kwargs):
        self.bound_tools.append(list(tools))
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.seen_messages.append(list(messages))
        return super()._generate(messages, stop=stop, run_manager=run_manager, **kwargs)


@contextmanager
def specialist_settings(**overrides):
    values = {
        **settings.llm.model_dump(),
        "advisor_context_tokens": 100_000,
        "context_chars_per_token": 1.0,
        **overrides,
    }
    with patch.object(settings, "llm", SimpleNamespace(**values)):
        yield


def output_message(schema, payload):
    return AIMessage("", tool_calls=[{
        "name": schema.__name__, "args": payload, "id": "structured-result",
    }])


RESEARCH_RESULT = {
    "status": "needs_info", "summary": "需要用户补充预算。",
    "questions": ["年预算是多少？"],
}


class SpecialistAgentTests(unittest.IsolatedAsyncioTestCase):
    async def test_researcher_returns_typed_result_and_does_not_replay_parent_history(self):
        model = RecordingModel(responses=[output_message(ResearchResult, RESEARCH_RESULT)])
        with specialist_settings(), patch.object(specialists, "build_chat_model", return_value=model):
            researcher = specialists.init_product_researcher()
            results = []

            async def wrapper(state, config):
                result = await researcher.ainvoke(
                    {"messages": [HumanMessage(state["messages"][-1].text)]},
                    config={**config, "tags": ["insurance_internal"]},
                )
                results.append(result)
                return {"messages": [AIMessage(result["structured_response"].summary)]}

            builder = StateGraph(MessagesState)
            builder.add_node("research_wrapper", wrapper)
            builder.add_edge(START, "research_wrapper")
            builder.add_edge("research_wrapper", END)
            parent = builder.compile(checkpointer=InMemorySaver())
            config = {"configurable": {"thread_id": "specialist-isolation"}}
            await parent.ainvoke({"messages": [HumanMessage("first-case-marker")]}, config)
            final = await parent.ainvoke({"messages": [HumanMessage("second-case-marker")]}, config)

        self.assertTrue(all(isinstance(result["structured_response"], ResearchResult) for result in results))
        self.assertEqual(len(model.seen_messages), 2)
        second_input = "\n".join(message.text for message in model.seen_messages[1])
        self.assertIn("second-case-marker", second_input)
        self.assertNotIn("first-case-marker", second_input)
        self.assertEqual(len(final["messages"]), 4, "private tool/output messages must stay outside parent history")
        names = {tool.name for tool in model.bound_tools[0]}
        self.assertEqual(names, {"query_candidate_products", "query_product_clause", "ResearchResult"})

    async def test_reviewer_returns_structured_repair_issue_with_read_only_tools(self):
        payload = {
            "decision": "RETURN", "summary": "一个产品事实缺少原文支持。",
            "issues": [{"code": "UNSUPPORTED_FACT", "location": "plan.items[0]",
                        "message": "请补充该产品条款依据。", "repair_target": "research"}],
        }
        model = RecordingModel(responses=[output_message(ReviewReport, payload)])
        with specialist_settings(), patch.object(specialists, "build_chat_model", return_value=model):
            reviewer = specialists.init_plan_reviewer()
            result = await reviewer.ainvoke({"messages": [HumanMessage("original-case-and-evidence-marker")]})

        report = result["structured_response"]
        self.assertIsInstance(report, ReviewReport)
        self.assertEqual(report.decision, "RETURN")
        self.assertEqual(report.issues[0].repair_target, "research")
        self.assertIn("original-case-and-evidence-marker", "\n".join(m.text for m in model.seen_messages[0]))
        self.assertEqual(
            {tool.name for tool in model.bound_tools[0]},
            {"query_candidate_products", "query_product_clause", "ReviewReport"},
        )

    async def test_context_budget_includes_structured_output_schema_before_model_call(self):
        initial = RecordingModel(responses=[output_message(ResearchResult, RESEARCH_RESULT)])
        task = {"messages": [HumanMessage("研究这一条简短需求。")]}
        with specialist_settings(), patch.object(specialists, "build_chat_model", return_value=initial):
            await specialists.init_product_researcher().ainvoke(task)

        actual_tools = initial.bound_tools[0]
        read_tools = [tool for tool in actual_tools if tool.name != "ResearchResult"]
        bare_count = count_tokens_approximately(initial.seen_messages[0], tools=read_tools, chars_per_token=1.0)
        full_count = count_tokens_approximately(initial.seen_messages[0], tools=actual_tools, chars_per_token=1.0)
        self.assertGreater(full_count, bare_count)
        guarded = RecordingModel(responses=[output_message(ResearchResult, RESEARCH_RESULT)])
        with (
            specialist_settings(advisor_context_tokens=bare_count),
            patch.object(specialists, "build_chat_model", return_value=guarded),
        ):
            agent = specialists.init_product_researcher()
            with self.assertRaises(ApplicationError) as caught:
                await agent.ainvoke(task)

        self.assertIn(caught.exception.code, {"CHAT_CONTEXT_TOO_LARGE", "CHAT_CONTEXT_CONFIGURATION_ERROR"})
        self.assertEqual(guarded.seen_messages, [], "the omitted structured schema must not evade the budget")

    async def test_repeated_read_tool_calls_stop_at_a_finite_specialist_limit(self):
        calls = []

        @tool("query_candidate_products")
        def candidate_reader(categories: list[str]) -> str:
            """Read an offline candidate fixture."""
            calls.append(categories)
            return "[]"

        @tool("query_product_clause")
        def clause_reader(query: str, product_id: int) -> str:
            """Read an offline clause fixture."""
            return "{}"

        model = RecordingModel(responses=[AIMessage("", tool_calls=[{
            "name": "query_candidate_products", "args": {"categories": ["medical"]},
            "id": "repeated-read",
        }])])
        with (
            specialist_settings(),
            patch.object(specialists, "build_chat_model", return_value=model),
            patch.object(specialists, "query_candidate_products", candidate_reader),
            patch.object(specialists, "query_product_clause", clause_reader),
        ):
            agent = specialists.init_product_researcher()
            with self.assertRaises(ToolCallLimitExceededError):
                await agent.ainvoke({"messages": [HumanMessage("研究医疗险候选")]}, {"recursion_limit": 200})

        self.assertGreater(len(calls), 0)
        self.assertLessEqual(len(calls), 12)
        self.assertLessEqual(len(model.seen_messages), 13)


if __name__ == "__main__":
    unittest.main()
