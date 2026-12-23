"""Exercise first-turn profile loading through real checkpointed agent graphs."""

import json
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import Field

from app.agents.middleware import load_profile_on_first_turn
from app.agents.schemas import InsuranceAgentContext
from app.agents.tools import find_personal_profile
from app.modules.insurance_plan.schemas import (
    PersonalProfileQueryResult, PersonalProfileRead,
)


class RecordingModel(FakeMessagesListChatModel):
    activity: Any = Field(exclude=True)
    seen_messages: list[list[BaseMessage]] = Field(default_factory=list)

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        if self.activity.active:
            raise AssertionError("Profile DB session is still open at model invocation")
        self.seen_messages.append(list(messages))
        return super()._generate(
            messages, stop=stop, run_manager=run_manager, **kwargs
        )


class ShortSessions:
    def __init__(self):
        self.active = 0
        self.opened = 0
        self.closed = 0

    def __call__(self):
        return ShortSession(self)


class ShortSession:
    def __init__(self, owner):
        self.owner = owner

    async def __aenter__(self):
        self.owner.active += 1
        self.owner.opened += 1
        return self

    async def __aexit__(self, *args):
        self.owner.active -= 1
        self.owner.closed += 1


class ProfileBootstrapTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.sessions = ShortSessions()
        self.queries = []
        self.failures_remaining = 0
        self.profile_results = {}
        now = datetime(2026, 11, 20, 12, tzinfo=timezone.utc)
        for user_id in (11, 22):
            self.profile_results[user_id] = PersonalProfileQueryResult(profiles=[
                PersonalProfileRead(
                    plan_id=uuid4(), plan_name=f"user-{user_id}-plan",
                    insured_profile={"owner_marker": user_id, "age": 30},
                    created_at=now, updated_at=now,
                )
            ])

        def service_for(session):
            async def query(user_id):
                self.assertIs(session.owner, self.sessions)
                self.assertEqual(self.sessions.active, 1)
                self.queries.append(user_id)
                if self.failures_remaining:
                    self.failures_remaining -= 1
                    raise RuntimeError("profile query failed")
                return self.profile_results[user_id]

            return SimpleNamespace(find_personal_profile=query)

        from app.agents.dependencies import agent_deps_scope

        scope = agent_deps_scope(
            session_factory=self.sessions,
            insurance_plan_service_builder=service_for,
        )
        scope.__enter__()
        self.addCleanup(scope.__exit__, None, None, None)
        self.saver = InMemorySaver()
        self.model = self.new_model()
        self.agent = self.new_agent(self.model)

    def new_model(self):
        return RecordingModel(
            activity=self.sessions, responses=[AIMessage(content="profile considered")]
        )

    def new_agent(self, model):
        return create_agent(
            model=model, tools=[find_personal_profile],
            middleware=[load_profile_on_first_turn],
            checkpointer=self.saver, context_schema=InsuranceAgentContext,
        )

    @staticmethod
    def config(thread_id="first-thread"):
        return {"configurable": {"thread_id": thread_id}}

    async def turn(self, *, agent=None, thread_id="first-thread", user_id=11, content="hello"):
        return await (agent or self.agent).ainvoke(
            {"messages": [HumanMessage(content=content)]},
            self.config(thread_id), context=InsuranceAgentContext(user_id=user_id),
        )

    def profile_payloads(self, messages):
        """Validate that every injected profile call has its matching result."""
        payloads = []
        for index, message in enumerate(messages):
            if not isinstance(message, AIMessage):
                continue
            for call in message.tool_calls:
                if call["name"] != "find_personal_profile":
                    continue
                self.assertEqual(call["args"], {})
                self.assertTrue(call["id"])
                self.assertLess(index + 1, len(messages))
                result = messages[index + 1]
                self.assertIsInstance(result, ToolMessage)
                self.assertEqual(result.tool_call_id, call["id"])
                self.assertEqual(result.name, "find_personal_profile")
                payloads.append(json.loads(result.content))
        return payloads

    async def test_first_model_input_already_has_profile_and_paired_messages(self):
        result = await self.turn()
        self.assertEqual(self.queries, [11])
        self.assertTrue(result["personal_profile_checked"])
        self.assertEqual(len(self.model.seen_messages), 1)
        payloads = self.profile_payloads(self.model.seen_messages[0])
        self.assertEqual(payloads, [self.profile_results[11].model_dump(mode="json")])
        self.assertEqual(self.sessions.opened, 1)
        self.assertEqual(self.sessions.closed, 1)
        self.assertEqual(self.sessions.active, 0)

    async def test_same_thread_multiple_turns_query_only_once(self):
        await self.turn(content="first question")
        result = await self.turn(content="second question")
        self.assertEqual(self.queries, [11])
        self.assertEqual(len(self.model.seen_messages), 2)
        self.assertEqual(len(self.profile_payloads(result["messages"])), 1)
        self.assertTrue(result["personal_profile_checked"])
        self.assertEqual(self.sessions.opened, self.sessions.closed)

    async def test_new_thread_queries_profile_again(self):
        await self.turn(thread_id="thread-a")
        result = await self.turn(thread_id="thread-b")
        self.assertEqual(self.queries, [11, 11])
        self.assertEqual(len(self.profile_payloads(result["messages"])), 1)
        self.assertEqual(len(self.model.seen_messages), 2)

    async def test_reconstructed_graph_reuses_checkpointed_checked_flag(self):
        await self.turn()
        restarted_model = self.new_model()
        restarted_agent = self.new_agent(restarted_model)
        result = await self.turn(
            agent=restarted_agent, content="after application restart"
        )
        self.assertEqual(self.queries, [11])
        self.assertTrue(result["personal_profile_checked"])
        self.assertEqual(len(restarted_model.seen_messages), 1)
        payloads = self.profile_payloads(restarted_model.seen_messages[0])
        self.assertEqual(payloads, [self.profile_results[11].model_dump(mode="json")])

    async def test_empty_profile_is_delivered_as_false_and_not_requeried(self):
        self.profile_results[11] = PersonalProfileQueryResult(profiles=[])
        await self.turn()
        result = await self.turn(content="follow-up")
        self.assertEqual(self.queries, [11])
        self.assertTrue(result["personal_profile_checked"])
        for messages in self.model.seen_messages:
            self.assertEqual(self.profile_payloads(messages), [
                {"profiles": [], "has_profile": False}
            ])

    async def test_profile_lookup_uses_each_runtime_user(self):
        await self.turn(thread_id="user-11-thread", user_id=11)
        await self.turn(thread_id="user-22-thread", user_id=22)
        self.assertEqual(self.queries, [11, 22])
        for messages, user_id in zip(self.model.seen_messages, (11, 22)):
            self.assertEqual(self.profile_payloads(messages), [
                self.profile_results[user_id].model_dump(mode="json")
            ])

    async def test_query_failure_does_not_mark_checked_or_call_model_then_retry_succeeds(self):
        self.failures_remaining = 1
        with self.assertRaisesRegex(RuntimeError, "profile query failed"):
            await self.turn()
        self.assertEqual(self.model.seen_messages, [])
        self.assertEqual(self.queries, [11])
        self.assertEqual(self.sessions.active, 0)
        self.assertEqual(self.sessions.opened, self.sessions.closed)
        failed = await self.agent.aget_state(self.config())
        self.assertFalse(failed.values.get("personal_profile_checked", False))
        self.assertEqual(self.profile_payloads(failed.values.get("messages", [])), [])
        # Resume the failed checkpoint; no synthetic "no profile" result was saved.
        result = await self.agent.ainvoke(
            None, self.config(), context=InsuranceAgentContext(user_id=11)
        )
        self.assertEqual(self.queries, [11, 11])
        self.assertTrue(result["personal_profile_checked"])
        self.assertEqual(len(self.model.seen_messages), 1)
        self.assertEqual(self.profile_payloads(self.model.seen_messages[0]), [
            self.profile_results[11].model_dump(mode="json")
        ])


class ProfileBootstrapWiringTests(unittest.TestCase):
    def test_actual_advisor_registers_profile_tool_and_bootstrap_middleware(self):
        from app.agents.insurance_advisor import init_insurance_advisor

        model, graph = object(), object()
        with (
            patch("app.agents.insurance_advisor.build_chat_model", return_value=model),
            patch("app.agents.insurance_advisor.create_agent", return_value=graph) as create,
            patch("app.agents.insurance_advisor.logger"),
        ):
            actual = init_insurance_advisor()
        self.assertIs(actual, graph)
        self.assertIs(create.call_args.kwargs["model"], model)
        self.assertIn(find_personal_profile, create.call_args.kwargs["tools"])
        self.assertIn(load_profile_on_first_turn, create.call_args.kwargs["middleware"])
        self.assertIs(create.call_args.kwargs["context_schema"], InsuranceAgentContext)


if __name__ == "__main__":
    unittest.main()
