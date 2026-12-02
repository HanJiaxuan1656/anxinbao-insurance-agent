"""Offline route-budget and request-preflight behavior regressions."""

import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from langchain_core.messages.utils import count_tokens_approximately
from langchain_core.utils.function_calling import convert_to_openai_tool

from app.agents import intent_router
from app.agents.schemas import RouteResult
from app.core.config import settings
from app.core.exceptions import ApplicationError
from app.modules.chat.schemas import ChatRequest
from app.modules.chat.service import ChatService


class RecordingRouteModel:
    """Concrete structured-output fake; never constructs a provider client."""

    def __init__(self):
        self.schema = None
        self.seen_messages = []

    def with_structured_output(self, schema, **kwargs):
        self.schema = schema
        return self

    async def ainvoke(self, messages, **kwargs):
        self.seen_messages.append(list(messages))
        return RouteResult(intent="recommendation_plan", reason="本轮用户咨询保险配置")


@contextmanager
def route_context_settings(**overrides):
    values = {
        **settings.llm.model_dump(),
        "route_context_tokens": 1600,
        "context_chars_per_token": 1.0,
        **overrides,
    }
    with patch.object(settings, "llm", SimpleNamespace(**values)):
        yield


class RouteContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_reject_preflight_checks_the_feedback_that_will_actually_enter_history(self):
        for handoff in (True, False):
            with self.subTest(handoff=handoff):
                decision = {"action": "reject", "draft_id": "a" * 32}
                if handoff:
                    decision.update(type="human_handoff_confirmation", feedback="长" * 20_000, reject_reason="short")
                else:
                    decision.update(reject_reason="长" * 20_000, feedback="short")
                request = ChatRequest(thread_id=uuid4(), decision=decision)
                lock = Mock(side_effect=AssertionError("oversized feedback reached lock"))
                service = ChatService(SimpleNamespace(), session_factory=Mock())
                try:
                    with route_context_settings(), patch("app.modules.chat.service.thread_operation", lock):
                        with self.assertRaises(ApplicationError) as caught:
                            await service.prepare_chat(user_id=7, request=request)
                finally:
                    await service.aclose()
                self.assertEqual(caught.exception.code, "CHAT_CONTEXT_TOO_LARGE")
                lock.assert_not_called()

    async def test_unused_feedback_field_cannot_reject_a_short_actual_instruction(self):
        class StopAtLock(Exception):
            pass

        for handoff in (True, False):
            with self.subTest(handoff=handoff):
                decision = {"action": "reject", "draft_id": "a" * 32}
                if handoff:
                    decision.update(type="human_handoff_confirmation", feedback="short", reject_reason="长" * 20_000)
                else:
                    decision.update(reject_reason="short", feedback="长" * 20_000)
                request = ChatRequest(thread_id=uuid4(), decision=decision)
                service = ChatService(SimpleNamespace(), session_factory=Mock())
                try:
                    with route_context_settings(), patch("app.modules.chat.service.thread_operation", side_effect=StopAtLock):
                        with self.assertRaises(StopAtLock):
                            await service.prepare_chat(user_id=7, request=request)
                finally:
                    await service.aclose()

    async def test_long_old_context_is_bounded_without_truncating_current_message(self):
        model = RecordingRouteModel()
        current = "我想给母亲配置医疗险，预算3000元。"
        old_context = "上轮工作流:recommendation_plan\n上轮AI回复:" + "旧条款说明" * 3000
        with (
            route_context_settings(),
            patch.object(intent_router, "build_chat_model", return_value=model),
        ):
            router = intent_router.IntentRouter()
            result = await router.route(current, old_context)
            budget = settings.llm.route_context_tokens
            ratio = settings.llm.context_chars_per_token

        self.assertEqual(result.intent, "recommendation_plan")
        self.assertIs(model.schema, RouteResult)
        self.assertEqual(len(model.seen_messages), 1)
        sent = model.seen_messages[0]
        text = "\n".join(message.text for message in sent)
        self.assertIn(current, text, "the current user request must stay intact")
        self.assertIn(intent_router.SYSTEM_PROMPT, text)
        self.assertFalse(old_context in text, "the complete oversized historical context was forwarded")
        self.assertRegex(text, r"截|省略|缩略|裁剪")
        estimated = count_tokens_approximately(
            sent, tools=[convert_to_openai_tool(RouteResult)], chars_per_token=ratio,
        )
        self.assertLessEqual(estimated, budget, "count system prompt and structured-output schema too")

    async def test_oversized_current_message_raises_budget_error_without_calling_model(self):
        model = RecordingRouteModel()
        with (
            route_context_settings(),
            patch.object(intent_router, "build_chat_model", return_value=model),
        ):
            router = intent_router.IntentRouter()
            with self.assertRaises(ApplicationError) as caught:
                await router.route("请推荐医疗险。" + "超长需求" * 2000, "")

        self.assertEqual(caught.exception.code, "CHAT_CONTEXT_TOO_LARGE")
        self.assertEqual(model.seen_messages, [], "budget errors must not be lowered to fallback")

    async def test_chat_preflight_rejects_oversized_message_before_lock_database_or_graph(self):
        lock_factory = Mock(side_effect=AssertionError("oversized request reached the thread lock"))
        sessions = Mock(side_effect=AssertionError("oversized request reached the database"))
        graph = SimpleNamespace(
            aget_state=AsyncMock(side_effect=AssertionError("oversized request read checkpoint state")),
            astream=Mock(side_effect=AssertionError("oversized request executed the graph")),
        )
        service = ChatService(graph, session_factory=sessions)
        request = ChatRequest(thread_id=uuid4(), message="长需求" * 3000)
        try:
            with (
                route_context_settings(),
                patch("app.modules.chat.service.thread_operation", lock_factory),
            ):
                with self.assertRaises(ApplicationError) as caught:
                    await service.prepare_chat(user_id=7, request=request)
        finally:
            await service.aclose()

        self.assertEqual(caught.exception.code, "CHAT_CONTEXT_TOO_LARGE")
        lock_factory.assert_not_called()
        sessions.assert_not_called()
        graph.aget_state.assert_not_called()
        graph.astream.assert_not_called()


if __name__ == "__main__":
    unittest.main()
