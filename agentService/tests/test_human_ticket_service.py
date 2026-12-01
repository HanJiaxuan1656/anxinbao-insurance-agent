"""Focused tests for persisted human handoff tickets."""

from contextlib import asynccontextmanager
from datetime import datetime, timezone
import unittest
from uuid import uuid4

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.common.models import Base
from app.core.exceptions import ApplicationError
from app.modules.human_ticket.models import HumanHandoffTicket
from app.modules.human_ticket.router import get_human_ticket_service, router
from app.modules.human_ticket.schemas import HandoffTicketCreate
from app.modules.human_ticket.service import HumanTicketService


class AsyncSessionFacade:
    """Small async facade over a synchronous SQLite session for offline tests."""

    def __init__(self, session: Session):
        self.session = session

    def add(self, value):
        self.session.add(value)

    def add_all(self, values):
        self.session.add_all(values)

    async def execute(self, statement):
        return self.session.execute(statement)

    async def scalar(self, statement):
        return self.session.scalar(statement)

    async def scalars(self, statement):
        return self.session.scalars(statement)

    async def flush(self):
        self.session.flush()

    async def commit(self):
        self.session.commit()

    async def rollback(self):
        self.session.rollback()

    @asynccontextmanager
    async def begin(self):
        try:
            yield self
            await self.commit()
        except BaseException:
            await self.rollback()
            raise


class HumanTicketServiceTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(self.engine, tables=[HumanHandoffTicket.__table__])
        self.session = AsyncSessionFacade(
            Session(self.engine, expire_on_commit=False)
        )
        self.service = HumanTicketService(self.session)
        self.owner = 11
        self.other_user = 22
        self.thread_id = uuid4()
        self.draft_id = uuid4()
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.session.session.close)

    def ticket_data(self):
        return HandoffTicketCreate(
            category="  理赔咨询 ",
            reason="  想确认住院理赔材料  ",
            contact_name="  张三 ",
            contact_phone="13812345678",
            policy_no="POL-2026-0001",
            preferred_time=" 工作日下午 ",
        )

    def test_create_is_idempotent_and_masks_sensitive_fields(self):
        first = self._run(
            self.service.create_or_get_ticket(
                self.owner, self.thread_id, self.draft_id, self.ticket_data()
            )
        )
        second = self._run(
            self.service.create_or_get_ticket(
                self.owner, self.thread_id, self.draft_id, self.ticket_data()
            )
        )

        self.assertEqual(first.id, second.id)
        self.assertEqual(first.status, "open")
        self.assertEqual(first.category, "理赔咨询")
        self.assertEqual(first.reason, "想确认住院理赔材料")
        self.assertEqual(first.contact_phone, "138****5678")
        self.assertEqual(first.policy_no, "POL-****-0001")
        raw_repr = repr(self.session.session.query(HumanHandoffTicket).one())
        self.assertNotIn("13812345678", raw_repr)
        self.assertNotIn("POL-2026-0001", raw_repr)
        self.assertEqual(
            self.session.session.query(HumanHandoffTicket).count(), 1
        )

    def test_list_and_get_enforce_ownership(self):
        ticket = self._run(
            self.service.create_or_get_ticket(
                self.owner, self.thread_id, self.draft_id, self.ticket_data()
            )
        )
        own = self._run(self.service.get_ticket(self.owner, ticket.id))
        self.assertEqual(own.id, ticket.id)
        self.assertEqual(len(self._run(self.service.list_tickets(self.owner))), 1)
        self.assertEqual(self._run(self.service.list_tickets(self.other_user)), [])
        with self.assertRaises(Exception):
            self._run(self.service.get_ticket(self.other_user, ticket.id))

    def test_create_schema_normalizes_and_rejects_invalid_input(self):
        data = HandoffTicketCreate(category="  咨询  ", reason="  需要帮助  ")
        self.assertEqual(data.category, "咨询")
        self.assertEqual(data.reason, "需要帮助")
        for kwargs in (
            {"category": "  ", "reason": "有效"},
            {"category": "有效", "reason": "  "},
            {"category": "有效", "reason": "x" * 2001},
            {"category": "有效", "reason": "有效", "contact_phone": "abc"},
        ):
            with self.assertRaises(ValueError):
                HandoffTicketCreate(**kwargs)

    def test_http_routes_use_x_user_id_and_masked_response(self):
        app = FastAPI()
        app.include_router(router)

        @app.exception_handler(ApplicationError)
        async def handle_error(request, exc):
            return JSONResponse(
                status_code=exc.status_code,
                content={"code": exc.code, "message": exc.message},
            )

        app.dependency_overrides[get_human_ticket_service] = lambda: self.service
        with TestClient(app) as client:
            response = client.post(
                "/api/v1/human-tickets",
                params={
                    "thread_id": str(self.thread_id),
                    "draft_id": str(self.draft_id),
                },
                headers={"x-user-id": str(self.owner)},
                json=self.ticket_data().model_dump(),
            )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["contact_phone"], "138****5678")
            ticket_id = response.json()["id"]
            listed = client.get(
                "/api/v1/human-tickets",
                headers={"x-user-id": str(self.owner)},
            )
            self.assertEqual(listed.status_code, 200)
            self.assertEqual(len(listed.json()), 1)
            foreign = client.get(
                f"/api/v1/human-tickets/{ticket_id}",
                headers={"x-user-id": str(self.other_user)},
            )
            self.assertEqual(foreign.status_code, 404)

    def _run(self, coroutine):
        import asyncio

        return asyncio.run(coroutine)


if __name__ == "__main__":
    unittest.main()
