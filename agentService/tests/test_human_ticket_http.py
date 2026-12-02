"""HTTP regressions for the server-owned handoff approval boundary."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from fastapi.sse import ServerSentEvent
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.exceptions import ApplicationError
from app.modules.chat.router import get_chat_service
from app.modules.human_ticket.models import HumanHandoffTicket
from app.modules.human_ticket.router import get_human_ticket_service, router
from app.modules.human_ticket.schemas import HandoffTicketCreate
from app.modules.human_ticket.service import HumanTicketNotFoundError, HumanTicketService
from tests.test_human_ticket_service import AsyncSessionFacade


KIND = "human_handoff_confirmation"
CURRENT = "a" * 32


class FakeChatService:
    def __init__(self, session, mode="success"):
        self.session = session
        self.mode = mode
        self.calls = []

    async def prepare_chat(self, user_id, request):
        self.calls.append((user_id, request))
        if request.thread_id != THREAD_ID or user_id != 7:
            raise HumanTicketNotFoundError
        if request.decision.get("draft_id") != CURRENT:
            from app.modules.human_ticket.confirmation import StaleHandoffDecisionError
            raise StaleHandoffDecisionError
        if self.mode == "missing":
            async def stream():
                if False:
                    yield None
            return stream()
        if self.mode == "error":
            async def stream():
                yield ServerSentEvent(event="error", data={"code": "CHAT_STREAM_ERROR", "message": "failed"})
            return stream()

        ticket = self.session.session.query(HumanHandoffTicket).one()
        async def stream():
            yield ServerSentEvent(event="additional_info", data={"handoff_ticket": {
                "id": str(ticket.id), "contact_phone": "138****5678", "policy_no": "A***",
            }})
            yield ServerSentEvent(event="done", data="[DONE]")
        return stream()

    async def aclose(self):
        return None


THREAD_ID = uuid4()


class HumanTicketHttpTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite+pysqlite:///:memory:", connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        from app.common.models import Base
        Base.metadata.create_all(self.engine, tables=[HumanHandoffTicket.__table__])
        self.session = AsyncSessionFacade(Session(self.engine, expire_on_commit=False))
        self.ticket = self._create_ticket()
        self.chat = FakeChatService(self.session)
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.session.session.close)

        app = FastAPI()
        app.include_router(router)

        @app.exception_handler(ApplicationError)
        async def handle_error(request, error):
            return JSONResponse(status_code=error.status_code, content={
                "code": error.code, "message": error.message,
            })

        app.dependency_overrides[get_chat_service] = lambda: self.chat
        app.dependency_overrides[get_human_ticket_service] = lambda: HumanTicketService(self.session)
        self.client = self.enterContext(TestClient(app))

    def _create_ticket(self):
        import asyncio
        return asyncio.run(HumanTicketService(self.session).create_or_get_ticket(
            7, THREAD_ID, UUID(CURRENT), HandoffTicketCreate(
                category="咨询", reason="需要人工协助", contact_phone="13812345678", policy_no="AB12",
            )
        ))

    def approval(self, **decision):
        payload = {"type": KIND, "action": "approve", "draft_id": CURRENT}
        payload.update(decision)
        return {"thread_id": str(THREAD_ID), "decision": payload}

    def post(self, payload, user_id=7):
        return self.client.post("/api/v1/human-tickets", headers={"x-user-id": str(user_id)}, json=payload)

    def test_post_accepts_only_server_owned_approval_envelope(self):
        response = self.post(self.approval())
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["contact_phone"], "138****5678")
        self.assertNotEqual(response.json()["policy_no"], "AB12")
        self.assertEqual(len(self.chat.calls), 1)
        self.assertEqual(self.chat.calls[0][1].decision["type"], KIND)

        for payload in (
            {"thread_id": str(uuid4()), "draft_id": str(uuid4()), "category": "自报", "reason": "绕过确认"},
            {"thread_id": str(THREAD_ID), "decision": {"action": "approve", "draft_id": CURRENT}},
            {"thread_id": str(THREAD_ID), "decision": {"type": "plan_confirmation", "action": "approve", "draft_id": CURRENT}},
            {"thread_id": str(THREAD_ID), "decision": {"type": KIND, "action": "discard", "draft_id": CURRENT}},
        ):
            with self.subTest(payload=payload):
                self.assertEqual(self.post(payload).status_code, 422)

    def test_post_uses_chat_ownership_and_stale_validation(self):
        self.assertEqual(self.post(self.approval(), user_id=8).status_code, 404)
        self.chat.calls.clear()
        stale = self.post({"thread_id": str(THREAD_ID), "decision": {
            "type": KIND, "action": "approve", "draft_id": "b" * 32,
        }})
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(self.session.session.query(HumanHandoffTicket).count(), 1)

    def test_validation_errors_omit_sensitive_inputs_at_every_depth(self):
        phone, policy = "13812345678x", "POL-INVALID-RAW!"
        payloads = [
            {"thread_id": str(THREAD_ID), "decision": {"type": KIND, "action": "approve", "draft_id": CURRENT},
             "contact_phone": phone, "policy_no": policy},
            {"thread_id": str(THREAD_ID), "decision": {"type": KIND, "action": "approve", "draft_id": CURRENT,
             "ticket": {"contact_phone": phone, "policy_no": policy}}},
        ]
        for payload in payloads:
            response = self.post(payload)
            self.assertEqual(response.status_code, 422, response.text)
            self.assertNotIn(phone, response.text)
            self.assertNotIn(policy, response.text)
            self.assertNotIn('"input"', response.text)

    def test_missing_ticket_or_stream_error_never_claims_success(self):
        for mode, expected in (("missing", 409), ("error", 502)):
            self.chat.mode = mode
            response = self.post(self.approval())
            self.assertEqual(response.status_code, expected, response.text)
            self.assertEqual(self.session.session.query(HumanHandoffTicket).count(), 1)


if __name__ == "__main__":
    unittest.main()
