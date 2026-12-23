import asyncio
import json
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4


@asynccontextmanager
async def _dummy_session():
    yield None

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from langchain.agents import create_agent
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command
from starlette.requests import ClientDisconnect

from app.agents.orchestrator import init_insurance_orchestrator
from app.agents.schemas import InsuranceAgentContext, InsuranceAgentState, RouteResult
from app.agents.tools import query_product_clause
from app.agents.workflows import chitchat, claim, handoff, routing
from app.agents.workflows import plan as plan_workflow
from app.core.exceptions import ApplicationError
from app.infra.thread_coordination import ThreadBusyError
from app.modules.auth.dependencies import get_current_user_id
from app.modules.chat.router import (
    ChatEventSourceResponse, _encode_stream, get_chat_service, router,
)
from app.modules.chat.schemas import ChatRequest
from app.modules.chat.service import ChatService
from app.modules.chat_thread.exceptions import ChatThreadNotFoundError
from app.modules.chat_thread.service import ChatThreadService


class MemoryOperations:
    def __init__(self):
        self.held = set()

    @asynccontextmanager
    async def operation(self, thread_id):
        if thread_id in self.held:
            raise ThreadBusyError
        self.held.add(thread_id)
        try:
            yield
        finally:
            self.held.remove(thread_id)


class Sessions:
    def __init__(self, exists=True):
        self.exists = exists
        self.active = 0
        self.opens = 0
        self.updates = []

    def __call__(self):
        return MemorySession(self)


class MemorySession:
    def __init__(self, owner):
        self.owner = owner

    async def __aenter__(self):
        self.owner.active += 1
        self.owner.opens += 1
        return self

    async def __aexit__(self, *args):
        self.owner.active -= 1

    async def scalar(self, statement):
        return SimpleNamespace(title="before") if self.owner.exists else None

    async def execute(self, statement):
        self.owner.updates.append(statement)

    @asynccontextmanager
    async def begin(self):
        yield self


class Model:
    def __init__(
        self,
        sessions,
        *,
        fail=False,
        wait_before=False,
        emit_custom=False,
        route_leak_text=None,
        interrupt_value=None,
        fallback_only_text=None,
    ):
        self.sessions = sessions
        self.fail = fail
        self.wait_before = wait_before
        self.emit_custom = emit_custom
        self.route_leak_text = route_leak_text
        self.interrupt_value = interrupt_value
        self.fallback_only_text = fallback_only_text
        self.pre_messages = []
        self.emit_new_final_on_interrupt = True
        self.emit_tool_call_chunk = False
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.closed = False
        self.calls = 0
        self.updated_states = []
        self.final_message = AIMessage(id="ai-final-1", content="你好\n世界")

    async def astream(self, *args, **kwargs):
        self.calls += 1
        assert self.sessions.active == 0, "DB session leaked into model stream"
        self.started.set()
        try:
            if self.wait_before:
                await self.release.wait()
            if self.route_leak_text:
                yield (
                    (),
                    "messages",
                    (
                        AIMessageChunk(content=self.route_leak_text),
                        {"langgraph_node": "route"},
                    ),
                )
            if self.emit_tool_call_chunk:
                yield (
                    (),
                    "messages",
                    (
                        AIMessageChunk(
                            content="我来查一下",
                            tool_call_chunks=[{"name": "query_product_clause", "args": "{}", "id": "tc-1", "index": 0}],
                        ),
                        {"langgraph_node": "recommendation_plan"},
                    ),
                )
            if self.emit_custom:
                yield (
                    (),
                    "custom",
                    {
                        "type": "additional_info",
                        "data": {"ref-001": {"clause_name": "条款.pdf", "content": "等待期90天"}},
                    },
                )
            if self.interrupt_value is None and self.fallback_only_text is None:
                yield (
                    (),
                    "messages",
                    (
                        AIMessageChunk(content="你好\n世界"),
                        {"langgraph_node": "recommendation_plan"},
                    ),
                )
            if self.fail:
                raise RuntimeError("simulated model failure")
        finally:
            self.closed = True

    async def aget_state(self, config):
        if self.calls == 0:
            return SimpleNamespace(values={"messages": list(self.pre_messages)}, interrupts=(), tasks=())
        final_msg = (
            AIMessage(id="ai-final-1", content=self.fallback_only_text)
            if self.fallback_only_text is not None
            else self.final_message
        )
        messages = list(self.pre_messages)
        if self.interrupt_value is None or self.emit_new_final_on_interrupt:
            messages.append(final_msg)
        interrupts = (
            (SimpleNamespace(value=self.interrupt_value),)
            if self.interrupt_value is not None
            else ()
        )
        return SimpleNamespace(
            values={"messages": messages},
            interrupts=interrupts,
            next=("confirm_plan",) if interrupts else (),
            tasks=(),
        )

    async def aupdate_state(self, config, values):
        self.updated_states.append((config, values))


class ChatServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.operations = MemoryOperations()
        self.patchers = [
            patch("app.modules.chat.service.thread_operation", self.operations.operation),
            patch("app.modules.chat_thread.service.thread_operation", self.operations.operation),
            patch("app.modules.chat.service.logger"),
        ]
        for patcher in self.patchers:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.sessions = Sessions()
        self.model = Model(self.sessions)
        self.service = ChatService(self.model, self.sessions)
        self.addAsyncCleanup(self.service.aclose)
        self.request = ChatRequest(thread_id=uuid4(), message="hello")

    async def test_short_sessions_and_activity_update_after_success(self):
        events = await self.service.prepare_chat(7, self.request)
        self.assertEqual(self.sessions.active, 0)
        self.assertEqual(self.model.calls, 0)
        result = [event async for event in events]
        self.assertEqual([event.event for event in result], ["message", "done"])
        self.assertEqual(self.sessions.opens, 2)
        self.assertEqual(self.sessions.active, 0)
        self.assertEqual(len(self.sessions.updates), 1)
        sql = str(self.sessions.updates[0])
        self.assertIn("updated_at=now()", sql)
        self.assertIn("user_id", sql)
        self.assertFalse(self.operations.held)

    async def test_prepared_but_unstarted_stream_releases_lock(self):
        await self.service.prepare_chat(7, self.request)
        self.assertIn(self.request.thread_id, self.operations.held)
        await self.service.aclose()
        self.assertFalse(self.operations.held)
        self.assertEqual(self.model.calls, 0)

    async def test_not_found_raised_before_stream_and_lock_released(self):
        self.sessions.exists = False
        with self.assertRaises(ChatThreadNotFoundError):
            await self.service.prepare_chat(7, self.request)
        self.assertEqual(self.sessions.active, 0)
        self.assertEqual(self.model.calls, 0)
        self.assertFalse(self.operations.held)

    async def test_same_thread_chat_rename_and_delete_are_rejected(self):
        await self.service.prepare_chat(7, self.request)
        second = ChatService(self.model, self.sessions)
        self.addAsyncCleanup(second.aclose)
        with self.assertRaises(ThreadBusyError):
            await second.prepare_chat(7, self.request)
        thread_service = ChatThreadService(SimpleNamespace(), SimpleNamespace())
        with self.assertRaises(ThreadBusyError):
            await thread_service.rename(self.request.thread_id, 7, "new")
        with self.assertRaises(ThreadBusyError):
            await thread_service.delete(self.request.thread_id, 7)
        self.assertEqual(self.sessions.opens, 1)

    async def test_different_thread_is_not_blocked(self):
        await self.service.prepare_chat(7, self.request)
        second = ChatService(self.model, self.sessions)
        self.addAsyncCleanup(second.aclose)
        await second.prepare_chat(7, ChatRequest(thread_id=uuid4(), message="other"))
        self.assertEqual(len(self.operations.held), 2)

    async def test_model_error_emits_error_not_success_and_releases_lock(self):
        self.model.fail = True
        events = await self.service.prepare_chat(7, self.request)
        result = [event async for event in events]
        self.assertEqual([event.event for event in result], ["message", "error"])
        self.assertEqual(result[-1].data["status"], 500)
        self.assertEqual(result[-1].data["code"], "CHAT_STREAM_ERROR")
        self.assertFalse(self.sessions.updates)
        self.assertFalse(self.operations.held)

    async def test_stream_application_error_preserves_http_status_in_sse_error(self):
        from app.modules.chat.service import StaleInterruptDraftError

        async def fail_with_app_error(*args, **kwargs):
            raise StaleInterruptDraftError
            yield  # pragma: no cover

        self.model.astream = fail_with_app_error
        events = await self.service.prepare_chat(7, self.request)
        result = [event async for event in events]
        self.assertEqual([event.event for event in result], ["error"])
        self.assertEqual(result[0].data["status"], 409)
        self.assertEqual(result[0].data["code"], "STALE_INTERRUPT_DRAFT")
        self.assertFalse(self.operations.held)

    async def test_close_after_first_token_closes_model_and_lock(self):
        events = await self.service.prepare_chat(7, self.request)
        self.assertEqual((await anext(events)).event, "message")
        await self.service.aclose()
        self.assertTrue(self.model.closed)
        self.assertFalse(self.operations.held)
        self.assertFalse(self.sessions.updates)

    async def test_cancellation_while_waiting_for_model_releases_lock(self):
        self.model.wait_before = True
        events = await self.service.prepare_chat(7, self.request)
        task = asyncio.create_task(anext(events))
        await self.model.started.wait()
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(self.model.closed)
        self.assertFalse(self.operations.held)

    async def test_idle_heartbeat_does_not_cancel_model(self):
        self.model.wait_before = True
        events = await self.service.prepare_chat(7, self.request)
        encoded = _encode_stream(events)
        with patch("app.modules.chat.router._PING_INTERVAL", 0.001):
            self.assertEqual(await anext(encoded), b": ping\n\n")
            self.assertFalse(self.model.closed)
            self.model.release.set()
            chunk = await anext(encoded)
        self.assertIn(b"event: message", chunk)
        payload = chunk.decode().split("data: ", 1)[1].strip()
        self.assertEqual(json.loads(payload), "你好\n世界")
        await encoded.aclose()
        self.assertFalse(self.operations.held)

    async def test_send_failure_closes_stream_and_releases_lock(self):
        events = await self.service.prepare_chat(7, self.request)
        response = ChatEventSourceResponse(_encode_stream(events))

        async def receive():
            await asyncio.Future()

        async def send(message):
            if message["type"] == "http.response.body":
                raise OSError("disconnected")

        scope = {"type": "http", "asgi": {"spec_version": "2.4"}}
        with self.assertRaises(ClientDisconnect):
            await response(scope, receive, send)
        self.assertTrue(self.model.closed)
        self.assertFalse(self.operations.held)

    async def test_route_output_is_filtered_and_fallback_message_is_pushed(self):
        self.model.route_leak_text = '{"intent":"recommendation_plan"}'
        self.model.fallback_only_text = "固定兜底回复"
        events = await self.service.prepare_chat(7, self.request)
        result = [event async for event in events]
        self.assertEqual([event.event for event in result], ["message", "done"])
        self.assertEqual(result[0].data, "固定兜底回复")

    async def test_advisor_streams_normal_text_but_withholds_a_split_card_claim(self):
        async def plan_chunks(*args, **kwargs):
            self.model.calls += 1
            for text in ("保障期", "为一年。", "请", "在方", "案卡片", "确认。"):
                yield ("recommendation_plan",), "messages", (
                    AIMessageChunk(id="draft", content=text), {"langgraph_node": "model"}
                )

        self.model.astream = plan_chunks
        self.model.final_message = AIMessage(content="本次未能生成方案草稿，未保存新方案。")
        events = await self.service.prepare_chat(7, self.request)
        self.assertEqual((await anext(events)).data, "保障期")
        rest = [e async for e in events]
        self.assertNotIn("方案卡片", "".join(str(e.data) for e in rest if e.event in ("message", "replace")))
        self.assertEqual(
            [e.event for e in rest],
            ["message", "replace", "done"],
        )
        self.assertIn("未能生成", next(e.data for e in rest if e.event == "replace"))

    async def test_cited_amount_is_not_streamed_before_evidence_check(self):
        async def chunks(*args, **kwargs):
            self.model.calls += 1
            yield (), "custom", {"type": "additional_info", "data": {
                "ref-001": {"content": "一般医疗300万元", "product_id": 16},
            }}
            yield (), "messages", (AIMessageChunk(content="一般医疗600万元[ref-001]"), {"langgraph_node": "model"})

        self.model.astream = chunks
        self.model.final_message = AIMessage(content="当前条款无法核实该金额。")
        events = await self.service.prepare_chat(7, self.request)
        result = [event async for event in events]
        self.assertEqual([e.event for e in result], ["additional_info", "message", "done"])
        self.assertEqual(result[1].data, self.model.final_message.text)

    async def test_draft_tokens_wait_for_the_validated_message_before_the_card(self):
        async def stream_draft(*args, **kwargs):
            self.model.calls += 1
            yield (), "custom", {"type": "plan_draft_pending"}
            for value in ("已生成方案草稿，请在确认卡片核对后点击确认", "投保"):
                yield (), "messages", (AIMessageChunk(id="draft", content=value), {"langgraph_node": "model"})

        self.model.astream = stream_draft
        self.model.interrupt_value = {"interrupt_type": "plan_confirm", "plan": {}, "draft_id": "d"}
        self.model.final_message = AIMessage(content="请核对并确认保存方案。")
        events = await self.service.prepare_chat(7, self.request)
        result = [event async for event in events]
        self.assertEqual([e.event for e in result], ["message", "interrupt", "done"])
        self.assertEqual(result[0].data, self.model.final_message.text)

    async def test_interrupt_emits_interrupt_and_persists_custom_info(self):
        self.model.emit_custom = True
        self.model.interrupt_value = {"confirm_info": "是否确认保存？", "plan": {"items": []}}
        events = await self.service.prepare_chat(7, self.request)
        result = [event async for event in events]
        self.assertEqual(
            [event.event for event in result],
            ["additional_info", "interrupt", "done"],
        )
        update = self.model.updated_states[0][1]
        self.assertIsInstance(update, Command)
        self.assertEqual(update.goto, ("confirm_plan",))
        self.assertEqual(update.update["additional_info"]["ai-final-1"]["ref-001"]["content"], "等待期90天")

    async def test_disconnect_at_interrupt_preserves_confirmation_when_saving_sources(self):
        self.model.emit_custom = True
        self.model.interrupt_value = {"interrupt_type": "plan_confirm", "draft_id": str(uuid4())}
        events = await self.service.prepare_chat(7, self.request)
        self.assertEqual((await anext(events)).event, "additional_info")
        self.assertEqual((await anext(events)).event, "interrupt")
        await self.service.aclose()

        self.assertEqual(len(self.model.updated_states), 1)
        update = self.model.updated_states[0][1]
        self.assertIsInstance(update, Command)
        self.assertEqual(update.goto, ("confirm_plan",))
        self.assertIn("ref-001", update.update["additional_info"]["ai-final-1"])

    async def test_interrupt_without_new_final_message_does_not_overwrite_previous_message(self):
        self.model.pre_messages = [AIMessage(id="old-ai-1", content="上一轮回答")]
        self.model.emit_custom = True
        self.model.interrupt_value = {"confirm_info": "是否确认保存？", "plan": {"items": []}}
        self.model.emit_new_final_on_interrupt = False
        events = await self.service.prepare_chat(7, self.request)
        result = [event async for event in events]
        self.assertEqual([event.event for event in result], ["additional_info", "interrupt", "done"])
        self.assertEqual(self.model.updated_states, [])

    async def test_tool_call_chunks_are_not_streamed_to_client(self):
        self.model.emit_tool_call_chunk = True
        events = await self.service.prepare_chat(7, self.request)
        result = [event async for event in events]
        self.assertEqual([event.event for event in result], ["message", "done"])
        self.assertEqual(result[0].data, "你好\n世界")

    async def test_ascii_tool_preamble_is_dropped_while_normal_ascii_prefix_flushes(self):
        async def stream_with_preamble(*args, **kwargs):
            self.model.calls += 1
            # 同一 run_id 在 tool_call_chunks 前先吐出英文过渡语，必须整段丢弃
            yield (
                (),
                "messages",
                (AIMessageChunk(id="lc_run--tool", content="I'll check "), {"langgraph_node": "claim"}),
            )
            yield (
                (),
                "messages",
                (AIMessageChunk(id="lc_run--tool", content="your policies now"), {"langgraph_node": "claim"}),
            )
            yield (
                (),
                "messages",
                (
                    AIMessageChunk(
                        id="lc_run--tool",
                        content="",
                        tool_call_chunks=[{"name": "list_my_policies", "args": "{}", "id": "tc-1", "index": 0}],
                    ),
                    {"langgraph_node": "claim"},
                ),
            )
            # 下一轮真正回复里以保单号等 ASCII 开头再接中文时，必须完整保留
            yield (
                (),
                "messages",
                (AIMessageChunk(id="lc_run--ans", content="POL-2026"), {"langgraph_node": "claim"}),
            )
            yield (
                (),
                "messages",
                (AIMessageChunk(id="lc_run--ans", content=" 是您的有效保单"), {"langgraph_node": "claim"}),
            )

        self.model.astream = stream_with_preamble
        self.model.final_message = AIMessage(id="lc_run--ans", content="POL-2026 是您的有效保单")
        events = await self.service.prepare_chat(7, self.request)
        result = [event async for event in events]
        self.assertEqual([event.event for event in result], ["message", "done"])
        self.assertEqual(result[0].data, "POL-2026 是您的有效保单")

    async def test_pure_ascii_reply_without_tool_call_flushes_at_end(self):
        async def pure_ascii_stream(*args, **kwargs):
            self.model.calls += 1
            yield (
                (),
                "messages",
                (AIMessageChunk(id="lc_run--plain", content="OK"), {"langgraph_node": "chitchat"}),
            )

        self.model.astream = pure_ascii_stream
        self.model.final_message = AIMessage(id="lc_run--plain", content="OK")
        events = await self.service.prepare_chat(7, self.request)
        result = [event async for event in events]
        self.assertEqual([event.event for event in result], ["message", "done"])
        self.assertEqual(result[0].data, "OK")

    async def test_chinese_tool_preamble_before_tool_call_is_dropped_while_normal_reply_streams(self):
        async def stream_with_zh_preamble(*args, **kwargs):
            self.model.calls += 1
            yield (
                (),
                "messages",
                (AIMessageChunk(id="lc_run--zh-tool", content="我先"), {"langgraph_node": "claim"}),
            )
            yield (
                (),
                "messages",
                (AIMessageChunk(id="lc_run--zh-tool", content="查询一下您名下可用于理赔的保单"), {"langgraph_node": "claim"}),
            )
            yield (
                (),
                "messages",
                (
                    AIMessageChunk(
                        id="lc_run--zh-tool",
                        content="",
                        tool_call_chunks=[{"name": "list_my_policies", "args": "{}", "id": "tc-1", "index": 0}],
                    ),
                    {"langgraph_node": "claim"},
                ),
            )
            yield (
                (),
                "messages",
                (AIMessageChunk(id="lc_run--zh-ans", content="您可以"), {"langgraph_node": "claim"}),
            )
            yield (
                (),
                "messages",
                (AIMessageChunk(id="lc_run--zh-ans", content="为该保单报案。"), {"langgraph_node": "claim"}),
            )

        self.model.astream = stream_with_zh_preamble
        self.model.final_message = AIMessage(id="lc_run--zh-ans", content="您可以为该保单报案。")
        events = await self.service.prepare_chat(7, self.request)
        result = [event async for event in events]
        self.assertEqual([event.event for event in result], ["message", "message", "done"])
        self.assertEqual("".join(e.data for e in result if e.event == "message"), "您可以为该保单报案。")

    async def test_flushed_text_before_tool_call_gets_paragraph_break_after_tool(self):
        async def stream_with_mid_tool_call(*args, **kwargs):
            self.model.calls += 1
            yield (
                (),
                "messages",
                (AIMessageChunk(id="lc_run--part1", content="可以。当前保费已在您的预算范围内。"), {"langgraph_node": "recommendation_plan"}),
            )
            yield (
                (),
                "messages",
                (
                    AIMessageChunk(
                        id="lc_run--part1",
                        content="",
                        tool_call_chunks=[{"name": "query_candidate_products", "args": "{}", "id": "tc-cand", "index": 0}],
                    ),
                    {"langgraph_node": "recommendation_plan"},
                ),
            )
            yield (
                (),
                "messages",
                (AIMessageChunk(id="lc_run--part2", content="以下是匹配的候选产品。"), {"langgraph_node": "recommendation_plan"}),
            )

        self.model.astream = stream_with_mid_tool_call
        self.model.final_message = AIMessage(
            id="lc_run--part2",
            content="可以。当前保费已在您的预算范围内。\n\n以下是匹配的候选产品。",
        )
        events = await self.service.prepare_chat(7, self.request)
        result = [event async for event in events]
        text = "".join(e.data for e in result if e.event == "message")
        self.assertEqual(text, "可以。当前保费已在您的预算范围内。\n\n以下是匹配的候选产品。")

    async def test_disconnect_after_custom_event_persists_additional_info_in_finally(self):
        self.model.emit_custom = True
        events = await self.service.prepare_chat(7, self.request)
        first = await anext(events)
        self.assertEqual(first.event, "additional_info")
        await self.service.aclose()
        self.assertEqual(len(self.model.updated_states), 1)
        self.assertIn("ref-001", self.model.updated_states[0][1]["additional_info"]["ai-final-1"])
        self.assertFalse(self.operations.held)

    async def test_receive_disconnect_cancels_pending_model(self):
        self.model.wait_before = True
        events = await self.service.prepare_chat(7, self.request)
        response = ChatEventSourceResponse(_encode_stream(events))

        async def receive():
            await self.model.started.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            pass

        scope = {"type": "http", "asgi": {"spec_version": "2.0"}}
        await asyncio.wait_for(response(scope, receive, send), timeout=1)
        self.assertTrue(self.model.closed)
        self.assertFalse(self.operations.held)


class ChatHttpTests(unittest.TestCase):
    def setUp(self):
        self.sessions = Sessions()
        self.model = Model(self.sessions)
        self.operations = MemoryOperations()
        patcher = patch("app.modules.chat.service.thread_operation", self.operations.operation)
        patcher.start()
        self.addCleanup(patcher.stop)
        logger_patcher = patch("app.modules.chat.service.logger")
        logger_patcher.start()
        self.addCleanup(logger_patcher.stop)
        app = FastAPI()
        app.include_router(router)

        @app.exception_handler(ApplicationError)
        async def application_error(request, exc):
            return JSONResponse(
                status_code=exc.status_code,
                content={"code": exc.code, "message": exc.message},
            )

        async def service_dependency():
            service = ChatService(self.model, self.sessions)
            try:
                yield service
            finally:
                await service.aclose()

        app.dependency_overrides[get_chat_service] = service_dependency
        app.dependency_overrides[get_current_user_id] = lambda: 7
        self.client = self.enterContext(TestClient(app))
        self.thread_id = uuid4()

    def send(self):
        return self.client.post(
            "/api/v1/chat",
            json={"thread_id": str(self.thread_id), "message": "hello"},
        )

    def test_missing_thread_returns_json_404_before_sse_headers(self):
        self.sessions.exists = False
        response = self.send()
        self.assertEqual(response.status_code, 404)
        self.assertIn("application/json", response.headers["content-type"])
        self.assertEqual(response.json()["code"], "CHAT_THREAD_NOT_FOUND")
        self.assertFalse(self.operations.held)

    def test_busy_thread_returns_json_409_before_sse_headers(self):
        self.operations.held.add(self.thread_id)
        response = self.send()
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "CHAT_THREAD_BUSY")
        self.assertEqual(self.sessions.opens, 0)

    def test_successful_http_stream_is_encoded_and_unbuffered(self):
        response = self.send()
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/event-stream", response.headers["content-type"])
        self.assertEqual(response.headers["x-accel-buffering"], "no")
        self.assertIn("event: message\ndata: \"你好\\n世界\"\n\n", response.text)
        self.assertIn("event: done", response.text)
        self.assertFalse(self.operations.held)

    def test_http_model_failure_emits_error_event(self):
        self.model.fail = True
        response = self.send()
        self.assertEqual(response.status_code, 200)
        self.assertIn("event: error", response.text)
        self.assertIn("CHAT_STREAM_ERROR", response.text)
        self.assertNotIn("event: done", response.text)
        self.assertFalse(self.operations.held)

    def test_whitespace_only_message_is_422_before_lock(self):
        response = self.client.post(
            "/api/v1/chat",
            json={"thread_id": str(self.thread_id), "message": "   \t\n "},
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.sessions.opens, 0)
        self.assertFalse(self.operations.held)

    def test_decision_without_pending_interrupt_returns_409_before_stream(self):
        response = self.client.post(
            "/api/v1/chat",
            json={"thread_id": str(self.thread_id), "decision": {"action": "approve"}},
        )
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["code"], "NO_PENDING_INTERRUPT")
        self.assertEqual(self.model.calls, 0)
        self.assertEqual(self.model.updated_states, [])
        self.assertFalse(self.operations.held)

    def test_decision_with_stale_or_missing_draft_id_returns_409(self):
        self.model.pre_interrupts = (
            SimpleNamespace(value={"draft_id": "draft-current", "confirm_info": "确认？", "plan": {}}),
        )
        # 模拟带 pre_interrupts 返回的 aget_state
        async def aget_state_with_interrupt(config):
            return SimpleNamespace(
                values={"messages": []},
                interrupts=self.model.pre_interrupts,
                tasks=(),
            )
        self.model.aget_state = aget_state_with_interrupt

        stale = self.client.post(
            "/api/v1/chat",
            json={
                "thread_id": str(self.thread_id),
                "decision": {"action": "approve", "draft_id": "draft-other"},
            },
        )
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json()["code"], "STALE_INTERRUPT_DRAFT")
        self.assertEqual(self.model.calls, 0)

        missing_draft = self.client.post(
            "/api/v1/chat",
            json={
                "thread_id": str(self.thread_id),
                "decision": {"action": "approve"},
            },
        )
        self.assertEqual(missing_draft.status_code, 409)
        self.assertEqual(missing_draft.json()["code"], "STALE_INTERRUPT_DRAFT")
        self.assertEqual(self.model.calls, 0)

    def test_decision_with_matching_draft_id_proceeds_to_stream(self):
        async def aget_state_with_interrupt(config):
            return SimpleNamespace(
                values={"messages": []},
                interrupts=(SimpleNamespace(value={"draft_id": "draft-ok", "confirm_info": "确认？", "plan": {}}),),
                tasks=(),
            )
        self.model.aget_state = aget_state_with_interrupt

        ok = self.client.post(
            "/api/v1/chat",
            json={
                "thread_id": str(self.thread_id),
                "decision": {"action": "approve", "draft_id": "draft-ok"},
            },
        )
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(self.model.calls, 1)
        self.assertIn("event: done", ok.text)

    def test_same_turn_multiple_candidate_products_are_merged_not_overwritten(self):
        async def two_candidate_batches(*args, **kwargs):
            self.model.calls += 1
            yield (
                (),
                "custom",
                {"type": "additional_info", "data": {"candidate_products": [{"id": 1, "name": "医疗险A"}]}},
            )
            yield (
                (),
                "custom",
                {"type": "additional_info", "data": {"candidate_products": [{"id": 2, "name": "重疾险B"}, {"id": 1, "name": "医疗险A-更新"}]}},
            )
            yield ((), "messages", (AIMessageChunk(content="为您推荐以下组合"), {"langgraph_node": "recommendation_plan"}))

        self.model.astream = two_candidate_batches
        response = self.client.post(
            "/api/v1/chat",
            json={"thread_id": str(self.thread_id), "message": "查医疗险和重疾险"},
        )
        self.assertEqual(response.status_code, 200)
        persisted = self.model.updated_states[0][1]["additional_info"]["ai-final-1"]["candidate_products"]
        self.assertEqual([item["id"] for item in persisted], [1, 2])
        self.assertEqual(persisted[0]["name"], "医疗险A-更新")
        self.assertEqual(persisted[1]["name"], "重疾险B")


class _MultiClauseFakeChatModel(BaseChatModel):
    """按轮次触发并行 + 串行条款检索的离线模型桩。"""

    def __init__(self, turns: list[list[AIMessage]]):
        super().__init__()
        self._turns = list(turns)
        self._turn_index = -1
        self._step_index = 0

    @property
    def _llm_type(self) -> str:
        return "multi-clause-fake"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        raise NotImplementedError

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        if messages and messages[-1].type == "human":
            self._turn_index += 1
            self._step_index = 0
        steps = self._turns[self._turn_index]
        reply = steps[self._step_index]
        self._step_index += 1
        return ChatResult(generations=[ChatGeneration(message=reply)])


class _TurnAwareFakeChatModel(_MultiClauseFakeChatModel):
    """首轮带 profile 预加载 ToolMessage 时，仍按最新 HumanMessage 切换轮次。"""

    _last_human_id: str | None = None

    async def _agenerate(self, messages, stop=None, run_manager=None, **kwargs):
        from langchain_core.messages import HumanMessage

        latest_human = next(
            (m for m in reversed(messages) if isinstance(m, HumanMessage)),
            None,
        )
        human_key = getattr(latest_human, "id", None) or getattr(
            latest_human, "content", None
        )
        if human_key != self._last_human_id:
            self._last_human_id = human_key
            self._turn_index += 1
            self._step_index = 0
        steps = self._turns[self._turn_index]
        reply = steps[self._step_index]
        self._step_index += 1
        return ChatResult(generations=[ChatGeneration(message=reply)])


class _StreamingPlanModel(_TurnAwareFakeChatModel):
    """按片段输出回复，使过早发送的草稿提示也能被测试捕获。"""

    async def _astream(self, messages, stop=None, run_manager=None, **kwargs):
        reply = (await self._agenerate(messages)).generations[0].message
        if reply.tool_calls:
            yield ChatGenerationChunk(message=AIMessageChunk(content="", tool_calls=reply.tool_calls))
            return
        for start in range(0, len(reply.text), 2):
            yield ChatGenerationChunk(message=AIMessageChunk(content=reply.text[start:start + 2]))


class MultiProductClauseCitationTests(unittest.TestCase):
    def setUp(self):
        self.sessions = Sessions()
        self.operations = MemoryOperations()
        for target in (
            patch("app.modules.chat.service.thread_operation", self.operations.operation),
            patch("app.modules.chat_thread.service.thread_operation", self.operations.operation),
            patch("app.modules.chat.service.logger"),
        ):
            target.start()
            self.addCleanup(target.stop)

        turns = [
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {"name": "query_product_clause", "args": {"query": "等待期", "product_id": 1}, "id": "call-p1"},
                        {"name": "query_product_clause", "args": {"query": "等待期", "product_id": 2}, "id": "call-p2"},
                    ],
                ),
                AIMessage(
                    content="",
                    tool_calls=[
                        {"name": "query_product_clause", "args": {"query": "免赔额", "product_id": 6}, "id": "call-p6"},
                    ],
                ),
                AIMessage(content="产品1为90天[ref-001]，产品2为180天[ref-002]，产品6免赔额1万[ref-003]。"),
            ],
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {"name": "query_product_clause", "args": {"query": "等待期", "product_id": 1}, "id": "call-t2-p1"},
                    ],
                ),
                AIMessage(content="新一轮查询产品1等待期仍为90天[ref-001]。"),
            ],
        ]
        sub = create_agent(
            model=_MultiClauseFakeChatModel(turns),
            tools=[query_product_clause],
            checkpointer=False,
            context_schema=InsuranceAgentContext,
        )
        builder = StateGraph(InsuranceAgentState, context_schema=InsuranceAgentContext)
        builder.add_node("advisor", sub)
        builder.add_edge(START, "advisor")
        builder.add_edge("advisor", END)
        self.agent = builder.compile(checkpointer=InMemorySaver())

        app = FastAPI()
        app.include_router(router)

        async def service_dependency():
            service = ChatService(self.agent, self.sessions)
            try:
                yield service
            finally:
                await service.aclose()

        app.dependency_overrides[get_chat_service] = service_dependency
        app.dependency_overrides[get_current_user_id] = lambda: 7
        self.client = self.enterContext(TestClient(app))
        self.thread_id = uuid4()

    @staticmethod
    def _parse_sse_additional_info(body: str) -> list[dict]:
        infos: list[dict] = []
        for chunk in body.split("\n\n"):
            lines = chunk.splitlines()
            event = next((line[6:].strip() for line in lines if line.startswith("event:")), None)
            if event != "additional_info":
                continue
            data = "\n".join(line[5:].lstrip() for line in lines if line.startswith("data:"))
            infos.append(json.loads(data))
        return infos

    def test_same_turn_multiple_clause_queries_do_not_overwrite_and_persist_all(self):
        chunks_by_product = {
            1: [SimpleNamespace(product_id=1, clause_name="产品1条款.pdf", section_path=["等待期"], content="等待期90天")],
            2: [SimpleNamespace(product_id=2, clause_name="产品2条款.pdf", section_path=["等待期"], content="等待期180天")],
            6: [SimpleNamespace(product_id=6, clause_name="产品6条款.pdf", section_path=["免赔额"], content="免赔额1万元")],
        }

        async def fake_retrieve(query: str, k: int, product_id: int):
            await asyncio.sleep(0)
            return chunks_by_product[product_id]

        with patch("app.rag.retriever", SimpleNamespace(retrieve=fake_retrieve)):
            res1 = self.client.post(
                "/api/v1/chat",
                json={"thread_id": str(self.thread_id), "message": "对比产品1、2、6条款"},
            )
            res2 = self.client.post(
                "/api/v1/chat",
                json={"thread_id": str(self.thread_id), "message": "再查一遍产品1等待期"},
            )

        self.assertEqual(res1.status_code, 200)
        self.assertEqual(res2.status_code, 200)

        streamed_turn1 = {}
        for info in self._parse_sse_additional_info(res1.text):
            streamed_turn1.update(info)
        self.assertEqual(sorted(streamed_turn1.keys()), ["ref-001", "ref-002", "ref-003"])
        self.assertEqual(
            {entry["product_id"] for entry in streamed_turn1.values()},
            {1, 2, 6},
        )

        # 通过历史接口读取 checkpointer 持久化状态，确认首轮三条与次轮引用均完整保留
        thread_service = ChatThreadService(self.sessions(), self.agent)
        thread_service.repository = SimpleNamespace(find_owned=AsyncMock(return_value=SimpleNamespace(id=self.thread_id)))
        history = asyncio.run(thread_service.get_history(self.thread_id, 7))
        assistant_msgs = [m for m in history.messages if m.role == "assistant"]
        self.assertEqual(len(assistant_msgs), 2)
        self.assertEqual(sorted(assistant_msgs[0].additional_info.keys()), ["ref-001", "ref-002", "ref-003"])
        self.assertEqual(
            {entry["product_id"] for entry in assistant_msgs[0].additional_info.values()},
            {1, 2, 6},
        )
        self.assertEqual(list(assistant_msgs[1].additional_info.keys()), ["ref-001"])
        self.assertEqual(assistant_msgs[1].additional_info["ref-001"]["product_id"], 1)


class RecommendationApprovalRoundTripTests(unittest.TestCase):
    """覆盖推荐后落库 candidate_products(aupdate_state) 再恢复确认的完整闭环。"""

    def setUp(self):
        self.sessions = Sessions()
        self.operations = MemoryOperations()
        for target in (
            patch("app.modules.chat.service.thread_operation", self.operations.operation),
            patch("app.modules.chat_thread.service.thread_operation", self.operations.operation),
            patch("app.modules.chat.service.logger"),
        ):
            target.start()
            self.addCleanup(target.stop)

        turns = [
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {"name": "query_candidate_products", "args": {"categories": ["medical"]}, "id": "tc-cand"},
                    ],
                ),
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "save_insurance_plan",
                            "args": {
                                "plan": {
                                    "plan_name": "基础医疗保障",
                                    "items": [{"product_id": 1, "product_name": "产品A", "category": "medical"}],
                                }
                            },
                            "id": "tc-save",
                        },
                    ],
                ),
                AIMessage(content="已生成方案草稿，请在确认卡片核对后点击确认投保：\n产品A"),
            ],
        ]
        self.client = self._build_client(turns)
        self.thread_id = uuid4()

    def _build_client(
        self,
        turns: list[list[AIMessage]],
        *,
        model_cls: type[_MultiClauseFakeChatModel] = _MultiClauseFakeChatModel,
    ):
        from app.agents import insurance_advisor

        fake_router = SimpleNamespace(
            route=AsyncMock(return_value=RouteResult(intent="recommendation_plan", reason="推荐方案"))
        )

        with (
            patch.object(routing, "IntentRouter", return_value=fake_router),
            patch.object(chitchat, "init_chitchat_agent", return_value=lambda state: {}),
            patch.object(insurance_advisor, "build_chat_model", return_value=model_cls(turns)),
            patch.object(claim, "init_claim_agent", return_value=lambda state: {}),
            patch.object(handoff, "init_human_handoff_agent", return_value=lambda state: {}),
        ):
            self.agent = init_insurance_orchestrator(InMemorySaver())

        app = FastAPI()
        app.include_router(router)

        @app.exception_handler(ApplicationError)
        async def application_error(request, exc):
            return JSONResponse(
                status_code=exc.status_code,
                content={"code": exc.code, "message": exc.message},
            )

        async def service_dependency():
            service = ChatService(self.agent, self.sessions)
            try:
                yield service
            finally:
                await service.aclose()

        app.dependency_overrides[get_chat_service] = service_dependency
        app.dependency_overrides[get_current_user_id] = lambda: 7
        return self.enterContext(TestClient(app))

    @staticmethod
    def _parse_sse_interrupt(body: str) -> dict:
        for chunk in body.split("\n\n"):
            lines = chunk.splitlines()
            event = next((line[6:].strip() for line in lines if line.startswith("event:")), None)
            if event != "interrupt":
                continue
            data = "\n".join(line[5:].lstrip() for line in lines if line.startswith("data:"))
            return json.loads(data)
        raise AssertionError("SSE stream did not emit interrupt event")

    def test_clause_fast_path_filters_stream_persists_sources_and_defers_profile(self):
        from app.agents.dependencies import agent_deps_scope
        from app.agents.evidence import capabilities
        from app.core.config import settings

        client = self._build_client([
            [AIMessage("一般医疗600万元[ref-001]。")],
            [AIMessage("请补充预算。")],
        ], model_cls=_StreamingPlanModel)
        product = SimpleNamespace(id=16, name="安心百万医疗险2026（家庭版）", insurer="安和财险",
                                  clause_name="家庭版条款.md", category="medical", status="active")
        clause = SimpleNamespace(product_id=16, clause_name=product.clause_name, section_path=[],
                                 content="一般医疗保险金额为300万元。")
        profile = AsyncMock(return_value={"has_profile": False})
        catalog = SimpleNamespace(list_products=AsyncMock(return_value=[product]))
        search = AsyncMock(return_value=[clause])
        thread = str(self.thread_id)
        with (
            patch.object(settings.rag, "clause_fast_path", True),
            patch.object(capabilities, "retrieval", True),
            patch("app.rag.retriever", SimpleNamespace(retrieve=search)),
            agent_deps_scope(
                session_factory=_dummy_session,
                insurance_plan_service_builder=lambda _: SimpleNamespace(find_personal_profile=profile),
                product_service_builder=lambda _: catalog,
            ),
        ):
            response = client.post("/api/v1/chat", json={"thread_id": thread, "message": f"{product.name}一般医疗额度是多少？"})
            self.assertIn("event: done", response.text)
            self.assertIn("无法核实", response.text)
            self.assertNotIn("600万", response.text)
            self.assertNotIn("event: replace", response.text)
            profile.assert_not_awaited()
            second = client.post("/api/v1/chat", json={"thread_id": thread, "message": "那帮我推荐一款"})
            self.assertIn("event: done", second.text)
            profile.assert_awaited_once_with(user_id=7)
            search.assert_awaited_once()
        service = ChatThreadService(self.sessions(), self.agent)
        service.repository = SimpleNamespace(find_owned=AsyncMock(return_value=object()))
        history = asyncio.run(service.get_history(self.thread_id, 7))
        self.assertEqual([m.role for m in history.messages], ["user", "assistant", "user", "assistant"])
        self.assertIn("无法核实", history.messages[1].content)
        self.assertEqual(history.messages[1].additional_info["ref-001"]["product_id"], 16)
        self.assertEqual(history.messages[-1].content, "请补充预算。")
        self.assertFalse(history.messages[-1].additional_info)

    def test_degraded_advisor_does_not_stream_or_store_unsupported_claim(self):
        from app.agents.dependencies import agent_deps_scope
        from app.agents.evidence import UNAVAILABLE, capabilities
        client = self._build_client([[AIMessage("牙科可报销90%[ref-123]")]], model_cls=_StreamingPlanModel)
        service = SimpleNamespace(find_personal_profile=AsyncMock(return_value={"profiles": [], "has_profile": False}))
        with (patch.object(capabilities, "retrieval", False),
              agent_deps_scope(
                  session_factory=lambda: _dummy_session(),
                  insurance_plan_service_builder=lambda _session: service,
              )):
            response = client.post("/api/v1/chat", json={"thread_id": str(self.thread_id), "message": "牙科报销吗"})
        self.assertIn(UNAVAILABLE, response.text)
        self.assertNotIn("90", response.text)
        history_service = ChatThreadService(self.sessions(), self.agent)
        history_service.repository = SimpleNamespace(find_owned=AsyncMock(return_value=object()))
        history = asyncio.run(history_service.get_history(self.thread_id, 7))
        self.assertEqual(history.messages[-1].content, UNAVAILABLE)

    def test_direct_purchase_returns_same_explanation_in_stream_and_history(self):
        response = self.client.post(
            "/api/v1/chat",
            json={"thread_id": str(self.thread_id), "message": "我要投保刚才这个方案"},
        )
        self.assertNotIn("event: interrupt", response.text)
        self.assertIn("event: done", response.text)
        history_service = ChatThreadService(self.sessions(), self.agent)
        history_service.repository = SimpleNamespace(find_owned=AsyncMock(return_value=object()))
        history = asyncio.run(history_service.get_history(self.thread_id, 7))
        self.assertIsNone(history.interrupt)
        self.assertEqual([m.role for m in history.messages], ["user", "assistant"])
        reply = history.messages[-1].content
        self.assertIn("保存方案不等于投保", reply)
        self.assertEqual(response.text.count(json.dumps(reply, ensure_ascii=False)), 1)

    def test_delete_waits_for_matching_operation_and_uses_server_targets(self):
        from datetime import datetime, timezone
        from app.modules.insurance_plan.schemas import PlanChange, PlanTarget

        target = PlanTarget(id=uuid4(), plan_name="保留直到确认", updated_at=datetime.now(timezone.utc))
        change = PlanChange(operation="delete", targets=[target], protected_count=1)
        service = SimpleNamespace(
            find_personal_profile=AsyncMock(return_value={"profiles": [], "has_profile": False}),
            prepare_change=AsyncMock(return_value=change),
            confirm_change=AsyncMock(return_value=True),
        )
        client = self._build_client([[
            AIMessage(content="", tool_calls=[{
                "name": "delete_insurance_plan", "args": {"request": {"all_plans": True}}, "id": "delete",
            }]),
            AIMessage(content="已经删除全部方案"),
        ]], model_cls=_StreamingPlanModel)
        thread = str(self.thread_id)
        from app.agents.dependencies import agent_deps_scope

        with agent_deps_scope(
            session_factory=lambda: _dummy_session(),
            insurance_plan_service_builder=lambda _session: service,
        ):
            res = client.post("/api/v1/chat", json={"thread_id": thread, "message": "请删除全部未投保方案"})
            self.assertIn("event: done", res.text)
            self.assertNotIn("已经删除", res.text)
            card = self._parse_sse_interrupt(res.text)
            self.assertEqual(card["change"]["targets"][0]["id"], str(target.id))
            self.assertEqual(card["action"], ["approve", "discard"])
            base = {"draft_id": card["draft_id"], "action": "approve"}
            for invalid in [base, dict(base, operation="update")]:
                response = client.post("/api/v1/chat", json={"thread_id": thread, "decision": invalid})
                self.assertEqual(response.status_code, 409)
            service.confirm_change.assert_not_awaited()
            ok = client.post("/api/v1/chat", json={
                "thread_id": thread, "decision": dict(base, operation="delete", payload={"targets": []})
            })
            self.assertIn("已删除 1 份", ok.text)
            service.confirm_change.assert_awaited_once_with(7, self.thread_id, UUID(card["draft_id"]), change)

    def test_recommend_persists_candidates_keeps_interrupt_and_approves(self):
        saved_plan_id = uuid4()
        plan_service = SimpleNamespace(
            find_personal_profile=AsyncMock(return_value=SimpleNamespace(profiles=[], has_profile=False)),
            validate_plan_products=AsyncMock(side_effect=lambda plan: plan),
            create_or_get_plan_from_draft=AsyncMock(return_value=saved_plan_id),
            get_plan=AsyncMock(return_value=None),
        )
        product_service = SimpleNamespace(
            list_candidates=AsyncMock(return_value=[{"id": 1, "name": "产品A", "category": "medical"}])
        )

        @asynccontextmanager
        async def fake_session_factory():
            yield SimpleNamespace()

        from app.agents.dependencies import agent_deps_scope

        with agent_deps_scope(
            session_factory=fake_session_factory,
            recommendation_service_builder=lambda _session: product_service,
            insurance_plan_service_builder=lambda _session: plan_service,
        ):
            rec_res = self.client.post(
                "/api/v1/chat",
                json={"thread_id": str(self.thread_id), "message": "帮我推荐医疗险"},
            )
            self.assertEqual(rec_res.status_code, 200)
            interrupt_payload = self._parse_sse_interrupt(rec_res.text)
            draft_id = interrupt_payload["draft_id"]
            self.assertTrue(draft_id)

            # 刷新历史时，中断确认卡片依然保留，且不再附带候选产品卡片数据
            thread_service = ChatThreadService(self.sessions(), self.agent)
            thread_service.repository = SimpleNamespace(
                find_owned=AsyncMock(return_value=SimpleNamespace(id=self.thread_id))
            )
            history = asyncio.run(thread_service.get_history(self.thread_id, 7))
            self.assertIsNotNone(history.interrupt)
            self.assertEqual(history.interrupt["draft_id"], draft_id)
            self.assertNotIn("candidate_products", history.messages[-1].additional_info or {})
            self.assertNotIn("确认投保", rec_res.text)
            self.assertIn("确认保存方案", history.messages[-1].content)
            self.assertNotIn("确认投保", history.messages[-1].content)
            self.assertEqual(rec_res.text.count(json.dumps(history.messages[-1].content, ensure_ascii=False)), 1)
            self.assertIn("不会扣款", interrupt_payload["confirm_info"])
            self.assertEqual(interrupt_payload["plan"]["status"], "uninsured")
            plan_service.create_or_get_plan_from_draft.assert_not_awaited()

            # 点击确认保存能够正常恢复并入库
            approve_res = self.client.post(
                "/api/v1/chat",
                json={
                    "thread_id": str(self.thread_id),
                    "decision": {"action": "approve", "draft_id": draft_id},
                },
            )
            self.assertEqual(approve_res.status_code, 200)
            self.assertIn(str(saved_plan_id), approve_res.text)
            self.assertIn("未投保", approve_res.text)
            plan_service.create_or_get_plan_from_draft.assert_awaited_once()

            # 重复提交同一个 draft_id 返回 409 拦截
            dup_res = self.client.post(
                "/api/v1/chat",
                json={
                    "thread_id": str(self.thread_id),
                    "decision": {"action": "approve", "draft_id": draft_id},
                },
            )
            self.assertEqual(dup_res.status_code, 409)
            self.assertEqual(dup_res.json()["code"], "NO_PENDING_INTERRUPT")

    def test_clause_query_plus_recommend_persists_sources_across_interrupt_reject_and_approve(self):
        turns = [
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {"name": "query_product_clause", "args": {"query": "等待期", "product_id": 1}, "id": "tc-clause-1"},
                    ],
                ),
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "save_insurance_plan",
                            "args": {
                                "plan": {
                                    "plan_name": "方案一",
                                    "items": [{"product_id": 1, "product_name": "产品A", "category": "medical"}],
                                }
                            },
                            "id": "tc-save-1",
                        },
                    ],
                ),
                AIMessage(content="等待期为90天[ref-001]，已为您生成方案一草稿。"),
            ],
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {"name": "query_product_clause", "args": {"query": "免赔额", "product_id": 1}, "id": "tc-clause-2"},
                    ],
                ),
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "save_insurance_plan",
                            "args": {
                                "plan": {
                                    "plan_name": "方案二",
                                    "items": [{"product_id": 1, "product_name": "产品A", "category": "medical"}],
                                }
                            },
                            "id": "tc-save-2",
                        },
                    ],
                ),
                AIMessage(content="免赔额为1万元[ref-001]，已按您的要求调整为方案二草稿。"),
            ],
        ]
        client = self._build_client(turns, model_cls=_TurnAwareFakeChatModel)

        saved_plan_id = uuid4()
        plan_service = SimpleNamespace(
            find_personal_profile=AsyncMock(return_value=SimpleNamespace(profiles=[], has_profile=False)),
            validate_plan_products=AsyncMock(side_effect=lambda plan: plan),
            create_or_get_plan_from_draft=AsyncMock(return_value=saved_plan_id),
        )

        async def fake_retrieve(query: str, k: int, product_id: int):
            if "免赔额" in query:
                return [SimpleNamespace(product_id=1, clause_name="产品A条款.pdf", section_path=["免赔额"], content="免赔额1万元")]
            return [SimpleNamespace(product_id=1, clause_name="产品A条款.pdf", section_path=["等待期"], content="等待期90天")]

        @asynccontextmanager
        async def fake_session_factory():
            yield SimpleNamespace()

        from app.agents.dependencies import agent_deps_scope

        with (
            patch("app.rag.retriever", SimpleNamespace(retrieve=fake_retrieve)),
            agent_deps_scope(
                session_factory=fake_session_factory,
                insurance_plan_service_builder=lambda _session: plan_service,
            ),
        ):
            rec_res = client.post(
                "/api/v1/chat",
                json={"thread_id": str(self.thread_id), "message": "查产品A等待期并帮我出方案"},
            )
            self.assertEqual(rec_res.status_code, 200)
            draft1 = self._parse_sse_interrupt(rec_res.text)["draft_id"]

            # aupdate_state 写入条款引用生成 update 检查点后，历史接口仍能同时恢复引用来源与待确认中断
            thread_service = ChatThreadService(self.sessions(), self.agent)
            thread_service.repository = SimpleNamespace(
                find_owned=AsyncMock(return_value=SimpleNamespace(id=self.thread_id))
            )
            hist1 = asyncio.run(thread_service.get_history(self.thread_id, 7))
            self.assertIsNotNone(hist1.interrupt)
            self.assertEqual(hist1.interrupt["draft_id"], draft1)
            self.assertEqual(hist1.messages[-1].additional_info["ref-001"]["content"], "等待期90天")
            self.assertIn("等待期为90天[ref-001]", hist1.messages[-1].content)
            self.assertIn("等待期为90天[ref-001]", rec_res.text)

            # 提交 reject 带着调整意见重做，产生第二轮引用与新草稿
            rej_res = client.post(
                "/api/v1/chat",
                json={
                    "thread_id": str(self.thread_id),
                    "decision": {"action": "reject", "reject_reason": "顺便看下免赔额并重出方案", "draft_id": draft1},
                },
            )
            self.assertEqual(rej_res.status_code, 200)
            draft2 = self._parse_sse_interrupt(rej_res.text)["draft_id"]
            self.assertNotEqual(draft2, draft1)

            hist2 = asyncio.run(thread_service.get_history(self.thread_id, 7))
            self.assertIsNotNone(hist2.interrupt)
            self.assertEqual(hist2.interrupt["draft_id"], draft2)
            self.assertEqual(hist2.messages[-1].additional_info["ref-001"]["content"], "免赔额1万元")

            # 最终使用新 draft_id 确认保存成功，且旧 draft_id 或重复提交均被拦截
            approve_res = client.post(
                "/api/v1/chat",
                json={
                    "thread_id": str(self.thread_id),
                    "decision": {"action": "approve", "draft_id": draft2},
                },
            )
            self.assertEqual(approve_res.status_code, 200)
            self.assertIn(str(saved_plan_id), approve_res.text)
            plan_service.create_or_get_plan_from_draft.assert_awaited_once()

            after_res = client.post(
                "/api/v1/chat",
                json={
                    "thread_id": str(self.thread_id),
                    "decision": {"action": "approve", "draft_id": draft2},
                },
            )
            self.assertEqual(after_res.status_code, 409)
            self.assertEqual(after_res.json()["code"], "NO_PENDING_INTERRUPT")

    @staticmethod
    def _draft_reply(name):
        return [
            AIMessage(content="", tool_calls=[{
                "name": "save_insurance_plan",
                "args": {"plan": {
                    "plan_name": name,
                    "items": [{"product_id": 1, "product_name": "产品A", "category": "medical"}],
                }},
                "id": str(uuid4()),
            }]),
            AIMessage("请核对这份方案。"),
        ]

    def _run_plan_retries(self, replies, *, reject, follow_up=None):
        turns = ([self._draft_reply("原方案")] if reject else []) + replies
        client = self._build_client(turns + (follow_up or []), model_cls=_StreamingPlanModel)
        self.retry_client = client
        service = SimpleNamespace(
            find_personal_profile=AsyncMock(return_value=SimpleNamespace(profiles=[], has_profile=False)),
            validate_plan_products=AsyncMock(side_effect=lambda plan: plan),
            create_or_get_plan_from_draft=AsyncMock(),
        )
        thread = {"thread_id": str(self.thread_id)}
        from app.agents.dependencies import agent_deps_scope

        with agent_deps_scope(
            session_factory=lambda: _dummy_session(),
            insurance_plan_service_builder=lambda _session: service,
        ):
            response = client.post("/api/v1/chat", json={**thread, "message": "请生成方案"})
            if reject:
                old_id = self._parse_sse_interrupt(response.text)["draft_id"]
                response = client.post("/api/v1/chat", json={**thread, "decision": {
                    "action": "reject", "reject_reason": "降低预算", "draft_id": old_id,
                }})
                self.assertNotIn(old_id, response.text)
        self.assertIn("event: done", response.text)
        self.assertNotIn("event: error", response.text)
        service.create_or_get_plan_from_draft.assert_not_awaited()
        history_service = ChatThreadService(self.sessions(), self.agent)
        history_service.repository = SimpleNamespace(find_owned=AsyncMock(return_value=object()))
        history = asyncio.run(history_service.get_history(self.thread_id, 7))
        streamed = "".join(
            json.loads(line[6:])
            for event in response.text.split("\n\n") if "event: message" in event
            for line in event.splitlines() if line.startswith("data: ")
        )
        self.assertEqual(streamed, history.messages[-1].content)
        self.assertEqual([msg.role for msg in history.messages], ["user", "assistant"] * (2 if reject else 1))
        return response.text, history

    def test_missing_plan_stops_with_one_truthful_reply_in_stream_and_history(self):
        for reject, attempts in ((False, 2), (True, 3)):
            with self.subTest(reject=reject):
                replies = [[AIMessage("已生成方案草稿，请在方案卡片确认。")] for _ in range(attempts)]
                body, history = self._run_plan_retries(replies, reject=reject)
                self.assertIsNone(history.interrupt)
                self.assertNotIn("event: interrupt", body)
                self.assertNotIn("已生成方案草稿", body)
                self.assertIn("未能生成", history.messages[-1].content)
                self.assertIn("未保存", history.messages[-1].content)
                state = asyncio.run(self.agent.aget_state({"configurable": {"thread_id": str(self.thread_id)}}))
                self.assertFalse(state.next)
                for field in ("pending_draft", "retry_state"):
                    self.assertIsNone(state.values[field])

    def test_failed_draft_omits_intro_before_a_false_claim(self):
        for text in ("我已为您生成方案草稿。", "好的，已经生成方案草稿。", "我已经为您生成了方案草稿。"):
            with self.subTest(text=text):
                _, history = self._run_plan_retries([
                    [AIMessage(text)], [AIMessage("请在方案卡片确认。")],
                ], reject=False)
                self.assertTrue(history.messages[-1].content.startswith("抱歉"))

    def test_failed_draft_keeps_prior_explanation_and_allows_a_fresh_request(self):
        prefix = "保障期为一年[ref-001]。"
        lookup = AIMessage(content="", tool_calls=[{
            "name": "query_product_clause", "args": {"query": "保障期", "product_id": 1}, "id": "tc-term",
        }])
        clause = SimpleNamespace(product_id=1, clause_name="保障条款", section_path=["期间"], content="保障期为一年")
        with patch("app.rag.retriever", SimpleNamespace(retrieve=AsyncMock(return_value=[clause]))):
            _, history = self._run_plan_retries([
                [lookup, AIMessage(prefix + "请在方案卡片确认。")],
                [AIMessage("方案草稿已生成。")],
            ], reject=False, follow_up=[self._draft_reply("新方案")])
        self.assertEqual(history.messages[-1].additional_info["ref-001"]["content"], clause.content)
        self.assertTrue(history.messages[-1].content.startswith(prefix))
        self.assertIn("未能生成", history.messages[-1].content)
        self.assertNotIn("卡片确认", history.messages[-1].content)
        from app.agents.dependencies import agent_deps_scope

        with (
            agent_deps_scope(
                session_factory=lambda: _dummy_session(),
            ),
            patch("app.modules.insurance_plan.service.InsurancePlanService.validate_plan_products", side_effect=lambda data: data),
        ):
            follow_up = self.retry_client.post(
                "/api/v1/chat", json={"thread_id": str(self.thread_id), "message": "再试一次"},
            )
        self.assertEqual(self._parse_sse_interrupt(follow_up.text)["plan"]["plan_name"], "新方案")
        self.assertNotIn("未能生成", follow_up.text)
        self.assertNotIn(prefix, follow_up.text)

    def test_last_rework_attempt_can_still_open_a_single_new_card(self):
        body, history = self._run_plan_retries([
            [AIMessage("我会重新推荐。")],
            [AIMessage("请在方案卡片确认。")],
            self._draft_reply("低预算方案"),
        ], reject=True)
        self.assertEqual(body.count("event: interrupt"), 1)
        self.assertEqual(history.interrupt["plan"]["plan_name"], "低预算方案")
        self.assertEqual(history.interrupt["draft_id"], self._parse_sse_interrupt(body)["draft_id"])
        self.assertEqual(history.messages[-1].content, "请核对这份方案。")

    def test_ordinary_retry_can_ask_for_more_information(self):
        body, history = self._run_plan_retries([
            [AIMessage("请在方案卡片确认。")],
            [AIMessage("请问您的预算是多少？")],
        ], reject=False)
        self.assertNotIn("event: interrupt", body)
        self.assertEqual(history.messages[-1].content, "请问您的预算是多少？")

    def test_retries_save_insurance_plan_when_model_claims_draft_without_tool_call(self):
        turns = [
            # 首轮：模型仅口头声称“并据此生成方案草稿提交确认...请在方案卡片确认”，漏调 save_insurance_plan
            [
                AIMessage(
                    content="已按您的条件完成保费试算，并据此生成方案草稿提交确认。请在方案卡片确认，确认后保存。"
                )
            ],
            # 图自动补推内部指令后：模型补调 save_insurance_plan 并产出有效中断
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "save_insurance_plan",
                            "args": {
                                "plan": {
                                    "plan_name": "学生医疗意外组合",
                                    "items": [
                                        {
                                            "product_id": 1,
                                            "product_name": "产品A",
                                            "category": "medical",
                                        }
                                    ],
                                }
                            },
                            "id": "tc-retry-save",
                        }
                    ],
                ),
                AIMessage(content="已补齐方案草稿并提交确认，请在下方方案卡片中操作。"),
            ],
        ]
        client = self._build_client(turns, model_cls=_TurnAwareFakeChatModel)

        saved_plan_id = uuid4()
        plan_service = SimpleNamespace(
            find_personal_profile=AsyncMock(
                return_value=SimpleNamespace(profiles=[], has_profile=False)
            ),
            validate_plan_products=AsyncMock(side_effect=lambda plan: plan),
            create_or_get_plan_from_draft=AsyncMock(return_value=saved_plan_id),
        )

        @asynccontextmanager
        async def fake_session_factory():
            yield SimpleNamespace()

        from app.agents.dependencies import agent_deps_scope

        with agent_deps_scope(
            session_factory=fake_session_factory,
            insurance_plan_service_builder=lambda _session: plan_service,
        ):
            rec_res = client.post(
                "/api/v1/chat",
                json={"thread_id": str(self.thread_id), "message": "需要"},
            )
            self.assertEqual(rec_res.status_code, 200)
            interrupt_payload = self._parse_sse_interrupt(rec_res.text)
            draft_id = interrupt_payload["draft_id"]
            self.assertEqual(interrupt_payload["plan"]["plan_name"], "学生医疗意外组合")

            approve_res = client.post(
                "/api/v1/chat",
                json={
                    "thread_id": str(self.thread_id),
                    "decision": {"action": "approve", "draft_id": draft_id},
                },
            )
            self.assertEqual(approve_res.status_code, 200)
            self.assertIn(str(saved_plan_id), approve_res.text)
            plan_service.create_or_get_plan_from_draft.assert_awaited_once()

    def test_chat_rejects_overlong_message_and_enforces_rate_limit(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        from app.core.config import settings
        from app.modules.auth.dependencies import get_current_user_id
        from app.modules.chat.router import get_chat_service, router as chat_router
        from app.modules.chat.schemas import MAX_CHAT_MESSAGE_LENGTH

        app = FastAPI()
        app.include_router(chat_router)
        app.dependency_overrides[get_current_user_id] = lambda: 7

        fake_service = SimpleNamespace(
            prepare_chat=AsyncMock(return_value=iter(())),
            aclose=AsyncMock(),
        )
        app.dependency_overrides[get_chat_service] = lambda: fake_service
        client = TestClient(app)

        overlong = client.post(
            "/api/v1/chat",
            json={"thread_id": str(self.thread_id), "message": "x" * (MAX_CHAT_MESSAGE_LENGTH + 1)},
        )
        self.assertEqual(overlong.status_code, 422)

        async def empty_events():
            if False:
                yield

        fake_service.prepare_chat = AsyncMock(side_effect=lambda *_a, **_kw: empty_events())
        with patch.object(settings.rate_limit, "chat_per_minute", 2):
            for _ in range(2):
                ok_res = client.post(
                    "/api/v1/chat",
                    json={"thread_id": str(self.thread_id), "message": "你好"},
                )
                self.assertEqual(ok_res.status_code, 200)
            limited = client.post(
                "/api/v1/chat",
                json={"thread_id": str(self.thread_id), "message": "你好"},
            )
            self.assertEqual(limited.status_code, 429)
