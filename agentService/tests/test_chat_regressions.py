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
from starlette.requests import ClientDisconnect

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
    def __init__(self, sessions, *, fail=False, wait_before=False):
        self.sessions = sessions
        self.fail = fail
        self.wait_before = wait_before
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.closed = False
        self.calls = 0

    async def astream_events(self, *args, **kwargs):
        self.calls += 1
        assert self.sessions.active == 0, "DB session leaked into model stream"
        self.started.set()
        try:
            if self.wait_before:
                await self.release.wait()
            yield {
                "event": "on_chat_model_stream",
                "data": {"chunk": SimpleNamespace(text="你好\n世界")},
            }
            if self.fail:
                raise RuntimeError("simulated model failure")
        finally:
            self.closed = True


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
