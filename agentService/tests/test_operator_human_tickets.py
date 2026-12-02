"""Operator-only access and lifecycle for callback tickets."""

import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, update
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.common.models import Base
from app.core.exceptions import ApplicationError
from app.modules.human_ticket.models import HumanHandoffTicket, HumanHandoffTicketEvent
from app.modules.human_ticket.operator_router import get_operator_ticket_service, router
from app.modules.human_ticket.schemas import HandoffTicketCreate
from app.modules.human_ticket.operator_service import OperatorHumanTicketService
from app.modules.human_ticket.service import HumanTicketService
from fastapi.responses import JSONResponse
from pydantic import SecretStr


class AsyncSessionFacade:
    def __init__(self, session: Session):
        self.session = session

    def add(self, value):
        self.session.add(value)

    async def flush(self):
        self.session.flush()

    async def commit(self):
        self.session.commit()

    async def rollback(self):
        self.session.rollback()

    async def refresh(self, value):
        self.session.refresh(value)

    async def scalar(self, statement):
        return self.session.scalar(statement)

    async def scalars(self, statement):
        return self.session.scalars(statement)


class OperatorHumanTicketTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(
            self.engine,
            tables=[HumanHandoffTicket.__table__, HumanHandoffTicketEvent.__table__],
        )
        self.db = AsyncSessionFacade(Session(self.engine, expire_on_commit=False))
        self.service = OperatorHumanTicketService(self.db)
        self.customer_service = HumanTicketService(self.db)
        app = FastAPI()
        app.include_router(router)

        @app.exception_handler(ApplicationError)
        async def handle_application_error(request, exc):
            return JSONResponse(
                status_code=exc.status_code,
                content={"code": exc.code, "message": exc.message},
            )

        app.dependency_overrides[get_operator_ticket_service] = lambda: self.service
        self.client = TestClient(app)
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.db.session.close)
        self.addCleanup(self.client.close)
        self.token_patch = patch(
            "app.modules.human_ticket.operator_router.settings.operator.api_token",
            SecretStr("operator-secret"),
        )
        self.token_patch.start()
        self.addCleanup(self.token_patch.stop)

    def _create_ticket(self, *, phone="13812345678"):
        import asyncio

        return asyncio.run(self.customer_service.create_or_get_ticket(
            user_id=1,
            thread_id=uuid4(),
            draft_id=uuid4(),
            data=HandoffTicketCreate(
                category="理赔咨询",
                reason="住院理赔需要确认材料",
                contact_phone=phone,
            ),
        ))

    def test_operator_endpoints_reject_missing_or_wrong_token(self):
        self._create_ticket()
        for headers in ({}, {"Authorization": "Bearer wrong"}):
            response = self.client.get("/api/v1/operator/human-tickets", headers=headers)
            self.assertEqual(response.status_code, 401)

    def test_operator_list_shows_full_phone_and_filters_by_status(self):
        ticket = self._create_ticket()
        headers = {"Authorization": "Bearer operator-secret"}
        response = self.client.get(
            "/api/v1/operator/human-tickets?status=open", headers=headers
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()[0]["contact_phone"], "13812345678")
        self.assertEqual(response.json()[0]["id"], str(ticket.id))
        filtered = self.client.get(
            "/api/v1/operator/human-tickets?status=resolved", headers=headers
        )
        self.assertEqual(filtered.json(), [])

    def test_contact_events_record_follow_up_and_terminal_outcomes(self):
        ticket = self._create_ticket()
        headers = {"Authorization": "Bearer operator-secret"}
        path = f"/api/v1/operator/human-tickets/{ticket.id}"
        taken = self.client.patch(path, headers=headers, json={"status": "in_progress"})
        no_answer = self.client.post(
            f"{path}/events",
            headers=headers,
            json={"outcome": "contact_no_answer", "note": "无人接听", "follow_up_at": "2026-12-03T09:00:00+08:00"},
        )
        self.assertEqual((taken.status_code, taken.json()["status"]), (200, "in_progress"))
        self.assertEqual((no_answer.status_code, no_answer.json()["status"]), (200, "in_progress"))
        self.assertEqual(no_answer.json()["events"][0]["outcome"], "contact_no_answer")
        self.assertEqual(no_answer.json()["events"][0]["note"], "无人接听")
        self.assertEqual(no_answer.json()["events"][0]["follow_up_at"], "2026-12-03T09:00:00")

        needs_rep = self.client.post(
            f"{path}/events", headers=headers,
            json={"outcome": "representative_requested", "note": "需要代表确认"},
        )
        self.assertEqual((needs_rep.status_code, needs_rep.json()["status"]), (200, "pending_representative"))

        taken_by_rep = self.client.patch(path, headers=headers, json={"status": "in_progress"})
        self.assertEqual(taken_by_rep.json()["status"], "in_progress")
        resolved = self.client.post(
            f"{path}/events", headers=headers, json={"outcome": "issue_resolved"}
        )
        self.assertEqual((resolved.status_code, resolved.json()["status"]), (200, "resolved"))
        reopened = self.client.patch(path, headers=headers, json={"status": "in_progress"})
        self.assertEqual(reopened.json()["status"], "in_progress")
        withdrawn = self.client.post(
            f"{path}/events", headers=headers, json={"outcome": "user_withdrew"}
        )
        self.assertEqual((withdrawn.status_code, withdrawn.json()["status"]), (200, "withdrawn"))
        terminal = self.client.post(
            f"{path}/events", headers=headers, json={"outcome": "issue_resolved"}
        )
        self.assertEqual(terminal.status_code, 409)
        self.assertEqual(len(self.client.get(path.rsplit("/", 1)[0], headers=headers).json()[0]["events"]), 4)

    def test_contact_event_validation_and_missing_ticket(self):
        ticket = self._create_ticket()
        headers = {"Authorization": "Bearer operator-secret"}
        path = f"/api/v1/operator/human-tickets/{ticket.id}/events"
        invalid = self.client.post(path, headers=headers, json={"outcome": "close_anyway"})
        too_long = self.client.post(
            path, headers=headers, json={"outcome": "follow_up_needed", "note": "x" * 1001}
        )
        missing = self.client.post(
            f"/api/v1/operator/human-tickets/{uuid4()}/events",
            headers=headers,
            json={"outcome": "contact_no_answer"},
        )
        self.assertEqual(invalid.status_code, 422)
        self.assertEqual(too_long.status_code, 422)
        self.assertEqual(missing.status_code, 404)

    def test_repeating_current_status_is_idempotent(self):
        ticket = self._create_ticket()
        ticket.status = "in_progress"
        self.db.session.commit()
        response = self.client.patch(
            f"/api/v1/operator/human-tickets/{ticket.id}",
            headers={"Authorization": "Bearer operator-secret"},
            json={"status": "in_progress"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "in_progress")

    def test_event_is_written_with_ticket_status_and_appears_in_operator_list(self):
        ticket = self._create_ticket()
        response = self.client.post(
            f"/api/v1/operator/human-tickets/{ticket.id}/events",
            headers={"Authorization": "Bearer operator-secret"},
            json={"outcome": "follow_up_needed", "note": "用户需要补充材料"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["status"], "in_progress")
        self.assertEqual(response.json()["events"][0]["note"], "用户需要补充材料")
        listed = self.client.get(
            "/api/v1/operator/human-tickets?status=in_progress",
            headers={"Authorization": "Bearer operator-secret"},
        )
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(listed.json()[0]["events"][0]["outcome"], "follow_up_needed")

    def test_historical_closed_ticket_is_not_reclassified_or_reopened(self):
        ticket = self._create_ticket()
        self.db.session.execute(
            update(HumanHandoffTicket)
            .where(HumanHandoffTicket.id == ticket.id)
            .values(status="closed")
        )
        self.db.session.commit()
        current = self.client.get(
            "/api/v1/operator/human-tickets",
            headers={"Authorization": "Bearer operator-secret"},
        )
        self.assertEqual(current.json()[0]["status"], "closed", current.json())
        response = self.client.post(
            f"/api/v1/operator/human-tickets/{ticket.id}/events",
            headers={"Authorization": "Bearer operator-secret"},
            json={"outcome": "user_withdrew"},
        )
        self.assertEqual(response.status_code, 409)
        after_rejected_event = self.client.get(
            "/api/v1/operator/human-tickets?status=closed",
            headers={"Authorization": "Bearer operator-secret"},
        )
        self.assertEqual(after_rejected_event.json()[0]["status"], "closed")
        self.assertEqual(after_rejected_event.json()[0]["events"], [])

    def test_operator_api_is_disabled_without_configured_token(self):
        self._create_ticket()
        with patch(
            "app.modules.human_ticket.operator_router.settings.operator.api_token", None
        ):
            response = self.client.get(
                "/api/v1/operator/human-tickets",
                headers={"Authorization": "Bearer operator-secret"},
            )
        self.assertEqual(response.status_code, 503)


if __name__ == "__main__":
    unittest.main()
