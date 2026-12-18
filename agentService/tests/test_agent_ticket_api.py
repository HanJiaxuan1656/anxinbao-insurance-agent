"""客服工作台接口测试：密钥校验、跨用户可见、脱敏差异与状态更新。"""

from contextlib import asynccontextmanager
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.common.models import Base
from app.core.config import settings
from app.core.exceptions import ApplicationError
from app.modules.audit.models import AgentAuditLog
from app.modules.audit.service import AgentAuditService
from app.modules.auth.dependencies import (
    get_auth_session_factory,
    get_current_user_id,
)
from app.modules.auth.models import User
from app.modules.auth.security import create_access_token
from app.modules.human_ticket.agent_router import (
    get_agent_audit_service,
    get_agent_ticket_service,
    router as agent_router,
)
from app.modules.human_ticket.agent_schemas import AGENT_TICKET_STATUSES
from app.modules.human_ticket.models import HumanHandoffTicket
from app.modules.human_ticket.router import (
    get_human_ticket_service,
    router as user_router,
)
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

    async def refresh(self, instance):
        self.session.refresh(instance)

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


class AgentTicketApiTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        Base.metadata.create_all(
            self.engine,
            tables=[User.__table__, HumanHandoffTicket.__table__, AgentAuditLog.__table__],
        )
        self.session = AsyncSessionFacade(
            Session(self.engine, expire_on_commit=False)
        )
        self.service = HumanTicketService(self.session)
        self.owner = 11
        self.other_user = 22
        self.key = "test-agent-secret"
        self.key_patcher = patch.object(settings.agent, "ticket_key", self.key)
        self.key_patcher.start()
        self.addCleanup(self.key_patcher.stop)
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.session.session.close)

    def make_ticket(self, user_id: int, category: str = "理赔咨询"):
        return self._run(
            self.service.create_or_get_ticket(
                user_id,
                uuid4(),
                uuid4(),
                HandoffTicketCreate(
                    category=category,
                    reason="我想咨询住院理赔材料",
                    contact_name="张三",
                    contact_phone="13812345678",
                    policy_no="POL-2026-0001",
                    preferred_time="工作日下午",
                ),
            )
        )

    def make_app(self, include_user_router: bool = False) -> FastAPI:
        app = FastAPI()
        app.include_router(agent_router)
        if include_user_router:
            app.include_router(user_router)

        @app.exception_handler(ApplicationError)
        async def handle_error(request, exc):
            return JSONResponse(
                status_code=exc.status_code,
                content={"code": exc.code, "message": exc.message},
            )

        @asynccontextmanager
        async def auth_session_factory():
            yield self.session

        app.dependency_overrides[get_agent_ticket_service] = lambda: self.service
        app.dependency_overrides[get_agent_audit_service] = lambda: AgentAuditService(self.session)
        app.dependency_overrides[get_auth_session_factory] = lambda: auth_session_factory
        if include_user_router:
            app.dependency_overrides[get_human_ticket_service] = lambda: self.service
            app.dependency_overrides[get_current_user_id] = lambda: self.owner
        return app

    def headers(self, key: str | None = None) -> dict[str, str]:
        if key is None:
            return {}
        return {"X-Agent-Key": key}

    def test_missing_or_wrong_key_is_rejected(self):
        app = self.make_app()
        with TestClient(app) as client:
            self.assertEqual(
                client.get("/api/v1/agent/human-tickets").status_code, 401
            )
            self.assertEqual(
                client.get(
                    "/api/v1/agent/human-tickets",
                    headers=self.headers("wrong-key"),
                ).status_code,
                401,
            )
            self.assertEqual(
                client.get(
                    "/api/v1/agent/human-tickets",
                    headers=self.headers(""),
                ).status_code,
                401,
            )

    def test_disabled_when_key_not_configured(self):
        app = self.make_app()
        ticket = self.make_ticket(self.owner)
        with patch.object(settings.agent, "ticket_key", None):
            with TestClient(app) as client:
                listed = client.get(
                    "/api/v1/agent/human-tickets", headers=self.headers(self.key)
                )
                patched = client.patch(
                    f"/api/v1/agent/human-tickets/{ticket.id}",
                    headers=self.headers(self.key),
                    json={"expected_updated_at": ticket.updated_at.isoformat(), "status": "resolved"},
                )
        self.assertEqual(listed.status_code, 503)
        self.assertEqual(patched.status_code, 503)

    def test_valid_key_lists_all_users_with_unmasked_contact(self):
        self.make_ticket(self.owner)
        self.make_ticket(self.other_user, category="投诉与纠纷")
        app = self.make_app()
        with TestClient(app) as client:
            response = client.get(
                "/api/v1/agent/human-tickets", headers=self.headers(self.key)
            )
        self.assertEqual(response.status_code, 200)
        rows = response.json()
        self.assertEqual(len(rows), 2)
        self.assertEqual({row["user_id"] for row in rows}, {self.owner, self.other_user})
        for row in rows:
            self.assertEqual(row["contact_phone"], "13812345678")
            self.assertEqual(row["policy_no"], "POL-2026-0001")
            self.assertEqual(row["status"], "open")
            self.assertIsNone(row["handler_note"])

    def test_user_endpoint_still_masks_sensitive_fields(self):
        created = self.make_ticket(self.owner)
        app = self.make_app(include_user_router=True)
        with TestClient(app) as client:
            updated = client.patch(
                f"/api/v1/agent/human-tickets/{created.id}",
                headers=self.headers(self.key),
                json={"expected_updated_at": created.updated_at.isoformat(), "status": "unreachable", "handler_note": "初次拨打无人接听"},
            )
            self.assertEqual(updated.status_code, 200)
            user_rows = client.get("/api/v1/human-tickets").json()
            agent_rows = client.get(
                "/api/v1/agent/human-tickets", headers=self.headers(self.key)
            ).json()
        self.assertEqual(user_rows[0]["contact_phone"], "138****5678")
        self.assertEqual(user_rows[0]["policy_no"], "POL-****-0001")
        self.assertEqual(user_rows[0]["status"], "unreachable")
        self.assertEqual(user_rows[0]["handler_note"], "初次拨打无人接听")
        self.assertIsNotNone(user_rows[0]["handled_at"])
        self.assertEqual(agent_rows[0]["contact_phone"], "13812345678")
        self.assertEqual(agent_rows[0]["policy_no"], "POL-2026-0001")
        self.assertNotIn("user_id", user_rows[0])

    def test_stale_ticket_update_is_rejected(self):
        ticket = self.make_ticket(self.owner)
        with TestClient(self.make_app()) as client:
            url = f"/api/v1/agent/human-tickets/{ticket.id}"
            headers = self.headers(self.key)
            self.assertEqual(client.patch(url, headers=headers, json={"status": "resolved"}).status_code, 422)
            data = dict(status="resolved", handler_note="处理完毕", expected_updated_at=ticket.updated_at.isoformat())
            saved = client.patch(url, headers=headers, json=data)
            self.assertEqual(saved.status_code, 200, saved.text)
            stale = client.patch(url, headers=headers, json=dict(data, status="in_progress", handler_note="旧备注"))
            self.assertEqual(stale.status_code, 409)
            latest = client.get("/api/v1/agent/human-tickets", headers=headers).json()[0]
            self.assertEqual(latest["handler_note"], "处理完毕")
            self.assertEqual(latest["status"], "resolved")

    def test_status_filter_and_invalid_filter(self):
        ticket = self.make_ticket(self.owner)
        self.make_ticket(self.other_user)
        app = self.make_app()
        with TestClient(app) as client:
            headers = self.headers(self.key)
            updated = client.patch(
                f"/api/v1/agent/human-tickets/{ticket.id}",
                headers=headers,
                json={"expected_updated_at": ticket.updated_at.isoformat(), "status": "escalated", "handler_note": "已上报理赔组复核"},
            )
            self.assertEqual(updated.status_code, 200)
            filtered = client.get(
                "/api/v1/agent/human-tickets?status=escalated", headers=headers
            )
            invalid = client.get(
                "/api/v1/agent/human-tickets?status=bogus", headers=headers
            )
        self.assertEqual(filtered.status_code, 200)
        self.assertEqual(len(filtered.json()), 1)
        self.assertEqual(filtered.json()[0]["status"], "escalated")
        self.assertEqual(invalid.status_code, 422)

        openapi_params = app.openapi()["paths"]["/api/v1/agent/human-tickets"]["get"]["parameters"]
        status_param = next(item for item in openapi_params if item["name"] == "status")
        enum_values = status_param["schema"]["anyOf"][0]["enum"]
        self.assertEqual(enum_values, list(AGENT_TICKET_STATUSES))

    def test_update_status_and_note_are_persisted(self):
        ticket = self.make_ticket(self.owner)
        app = self.make_app()
        with TestClient(app) as client:
            headers = self.headers(self.key)
            response = client.patch(
                f"/api/v1/agent/human-tickets/{ticket.id}",
                headers=headers,
                json={"expected_updated_at": ticket.updated_at.isoformat(), "status": "unreachable", "handler_note": "  两次回电无人接听  "},
            )
            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertEqual(body["status"], "unreachable")
            self.assertEqual(body["handler_note"], "两次回电无人接听")
            self.assertIsNotNone(body["handled_at"])
            listed = client.get("/api/v1/agent/human-tickets", headers=headers).json()
        self.assertEqual(listed[0]["status"], "unreachable")
        self.assertEqual(listed[0]["handler_note"], "两次回电无人接听")

    def test_escalated_requires_note(self):
        ticket = self.make_ticket(self.owner)
        app = self.make_app()
        with TestClient(app) as client:
            headers = self.headers(self.key)
            missing = client.patch(
                f"/api/v1/agent/human-tickets/{ticket.id}",
                headers=headers,
                json={"expected_updated_at": ticket.updated_at.isoformat(), "status": "escalated", "handler_note": "   "},
            )
            valid = client.patch(
                f"/api/v1/agent/human-tickets/{ticket.id}",
                headers=headers,
                json={"expected_updated_at": ticket.updated_at.isoformat(), "status": "escalated", "handler_note": "需上级介入"},
            )
        self.assertEqual(missing.status_code, 422)
        self.assertEqual(valid.status_code, 200)
        self.assertEqual(valid.json()["status"], "escalated")

    def test_invalid_status_and_unknown_ticket(self):
        ticket = self.make_ticket(self.owner)
        app = self.make_app()
        with TestClient(app) as client:
            headers = self.headers(self.key)
            invalid = client.patch(
                f"/api/v1/agent/human-tickets/{ticket.id}",
                headers=headers,
                json={"expected_updated_at": ticket.updated_at.isoformat(), "status": "bogus"},
            )
            missing = client.patch(
                f"/api/v1/agent/human-tickets/{uuid4()}",
                headers=headers,
                json={"expected_updated_at": ticket.updated_at.isoformat(), "status": "resolved"},
            )
        self.assertEqual(invalid.status_code, 422)
        self.assertEqual(missing.status_code, 404)
        self.assertEqual(missing.json()["code"], "AGENT_TICKET_NOT_FOUND")

    def test_update_refreshes_expired_updated_at_before_serialization(self):
        created = self.make_ticket(self.owner)
        original_flush = self.session.flush
        original_refresh = self.session.refresh
        refreshed = []

        async def expiring_flush():
            await original_flush()
            obj = self.session.session.get(HumanHandoffTicket, created.id)
            if obj is not None:
                self.session.session.expire(obj, ["updated_at"])

        async def tracked_refresh(instance):
            refreshed.append(instance.id)
            await original_refresh(instance)

        self.session.flush = expiring_flush
        self.session.refresh = tracked_refresh
        app = self.make_app()
        with TestClient(app) as client:
            response = client.patch(
                f"/api/v1/agent/human-tickets/{created.id}",
                headers=self.headers(self.key),
                json={"expected_updated_at": created.updated_at.isoformat(), "status": "in_progress", "handler_note": "正在核实"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(refreshed, [created.id])
        self.assertEqual(response.json()["status"], "in_progress")

    def test_rbac_bearer_jwt_and_ticket_audit_logs(self):
        with Session(self.engine) as db:
            db.add_all([
                User(id=101, username="normal_user", email="u@example.com", password_hash="h", role="user", status="active"),
                User(id=102, username="cs_agent", email="a@example.com", password_hash="h", display_name="客服专员小王", role="agent", status="active"),
            ])
            db.commit()
        user_token, _ = create_access_token(101)
        agent_token, _ = create_access_token(102)
        ticket = self.make_ticket(self.owner)
        app = self.make_app()
        with TestClient(app) as client:
            forbidden = client.get(
                "/api/v1/agent/human-tickets",
                headers={"Authorization": f"Bearer {user_token}"},
            )
            self.assertEqual(forbidden.status_code, 403)
            with patch.object(settings.agent, "ticket_key", None):
                allowed = client.patch(
                    f"/api/v1/agent/human-tickets/{ticket.id}",
                    headers={"Authorization": f"Bearer {agent_token}"},
                    json={
                        "expected_updated_at": ticket.updated_at.isoformat(),
                        "status": "in_progress",
                        "handler_note": "已由客服专员接手",
                    },
                )
                self.assertEqual(allowed.status_code, 200, allowed.text)
                logs = client.get(
                    f"/api/v1/agent/human-tickets/{ticket.id}/audit-logs",
                    headers={"Authorization": f"Bearer {agent_token}"},
                )
                self.assertEqual(logs.status_code, 200, logs.text)
                log_rows = logs.json()
                self.assertEqual(len(log_rows), 1)
                self.assertEqual(log_rows[0]["operator_type"], "user_role")
                self.assertEqual(log_rows[0]["operator_id"], 102)
                self.assertEqual(log_rows[0]["operator_name"], "客服专员小王")
                self.assertEqual(log_rows[0]["after_state"]["status"], "in_progress")

    def _run(self, coroutine):
        import asyncio

        return asyncio.run(coroutine)


if __name__ == "__main__":
    unittest.main()
