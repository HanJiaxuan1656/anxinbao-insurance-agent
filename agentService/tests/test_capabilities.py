import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from structlog.contextvars import get_contextvars
from app.core.capabilities import capabilities
from app.core.tracing import RequestTracing


class CapabilityTests(unittest.IsolatedAsyncioTestCase):
    async def test_request_ids_do_not_cross_streams(self):
        barrier = asyncio.Barrier(2)
        async def handler(scope, receive, send):
            start = get_contextvars()["request_id"]
            await barrier.wait()
            await send({"type": "http.response.start", "status": 200})
            self.assertEqual(get_contextvars()["request_id"], start)

        async def request():
            headers = {}
            async def send(frame):
                headers.update(frame["headers"])
                self.assertEqual(headers[b"x-request-id"].decode(), get_contextvars()["request_id"])
            await RequestTracing(handler)({"type": "http"}, None, send)
            self.assertNotIn("request_id", get_contextvars())
            return headers[b"x-request-id"]
        a, b = await asyncio.gather(request(), request())
        self.assertNotEqual(a, b)

    async def test_recover_after_pause_without_replaying(self):
        app = SimpleNamespace(state=SimpleNamespace(agent=object()))
        with (patch.object(capabilities, "retrieval", False), patch.object(capabilities, "retry_at", 0),
              patch("app.core.capabilities.monotonic", side_effect=[100, 105, 116])):
            capabilities.pause_chat()
            self.assertFalse(capabilities.snapshot(app)["chat"])
            self.assertTrue(capabilities.snapshot(app)["chat"])

    async def test_no_model_key_keeps_core_ready(self):
        from app.main import app, lifespan, readiness
        from app.core.config import settings
        from unittest.mock import AsyncMock
        with (patch.object(settings.dashscope, "api_key", ""),
              patch.object(settings.llm, "route_provider", "dashscope"),
              patch("app.infra.database.check_database", AsyncMock()) as db,
              patch("app.infra.database.close_database", AsyncMock()),
              patch("app.main.close_checkpointer", AsyncMock()),
              patch("app.main.init_checkpointer", AsyncMock()) as checkpoint,
              patch("app.main.get_jwt_secret", return_value="offline")):
            async with lifespan(app):
                self.assertEqual(await readiness(), {"status": "ready"})
                self.assertEqual(capabilities.snapshot(app), {"chat": False, "retrieval": False})
                checkpoint.assert_not_awaited()
                db.side_effect = RuntimeError("offline")
                self.assertEqual((await readiness()).status_code, 503)

    async def test_retry_recovers(self):
        from app.main import _supervise
        attempts = []
        async def initialize():
            attempts.append(True)
            if len(attempts) == 1:
                raise RuntimeError("offline")
        with patch("app.main.asyncio.sleep") as sleep:
            await _supervise("chat", initialize)
            sleep.assert_awaited_once_with(1)
        self.assertEqual(len(attempts), 2)
