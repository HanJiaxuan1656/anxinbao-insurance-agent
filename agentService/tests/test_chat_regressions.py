import asyncio
import json
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from langchain.agents import create_agent
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from starlette.requests import ClientDisconnect

from app.agents.schemas import InsuranceAgentContext, InsuranceAgentState
from app.agents.tools import query_product_clause
from app.core.exceptions import ApplicationError
from app.infra.thread_coordination import ThreadBusyError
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
        self.assertEqual(result[-1].data["code"], "CHAT_STREAM_ERROR")
        self.assertFalse(self.sessions.updates)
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

    async def test_interrupt_emits_interrupt_and_persists_custom_info(self):
        self.model.emit_custom = True
        self.model.interrupt_value = {"confirm_info": "是否确认保存？", "plan": {"items": []}}
        events = await self.service.prepare_chat(7, self.request)
        result = [event async for event in events]
        self.assertEqual(
            [event.event for event in result],
            ["additional_info", "interrupt", "done"],
        )
        self.assertEqual(
            self.model.updated_states[0][1]["additional_info"]["ai-final-1"]["ref-001"]["content"],
            "等待期90天",
        )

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
        self.client = self.enterContext(TestClient(app))
        self.thread_id = uuid4()

    def send(self):
        return self.client.post(
            "/api/v1/chat", headers={"x-user-id": "7"},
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
            "/api/v1/chat", headers={"x-user-id": "7"},
            json={"thread_id": str(self.thread_id), "message": "   \t\n "},
        )
        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.sessions.opens, 0)
        self.assertFalse(self.operations.held)

    def test_decision_without_pending_interrupt_returns_409_before_stream(self):
        response = self.client.post(
            "/api/v1/chat", headers={"x-user-id": "7"},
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
            "/api/v1/chat", headers={"x-user-id": "7"},
            json={
                "thread_id": str(self.thread_id),
                "decision": {"action": "approve", "draft_id": "draft-other"},
            },
        )
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json()["code"], "STALE_INTERRUPT_DRAFT")
        self.assertEqual(self.model.calls, 0)

        missing_draft = self.client.post(
            "/api/v1/chat", headers={"x-user-id": "7"},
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
            "/api/v1/chat", headers={"x-user-id": "7"},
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
            "/api/v1/chat", headers={"x-user-id": "7"},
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
            checkpointer=True,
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
                "/api/v1/chat", headers={"x-user-id": "7"},
                json={"thread_id": str(self.thread_id), "message": "对比产品1、2、6条款"},
            )
            res2 = self.client.post(
                "/api/v1/chat", headers={"x-user-id": "7"},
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
