"""Offline tests for registration, login, JWT verification, and protected route auth."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, exc as sa_exc
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.core.exceptions import ApplicationError
from app.infra.database import get_session
from app.modules.auth.dependencies import get_auth_session_factory
from app.modules.auth.models import User
from app.modules.auth.router import router as auth_router
from app.modules.auth.security import (
    create_access_token,
    get_jwt_secret,
    hash_password,
    verify_password,
)
from app.modules.chat.router import router as chat_router
from app.modules.chat_thread.models import ChatThread
from app.modules.chat_thread.router import router as chat_thread_router
from app.modules.human_ticket.router import router as human_ticket_router
from app.modules.insurance_plan.router import router as insurance_plan_router


class _TransactionContext:
    def __init__(self, facade: "AsyncAuthSessionFacade") -> None:
        self._facade = facade

    async def __aenter__(self):
        if self._facade.in_transaction:
            raise sa_exc.InvalidRequestError(
                "A transaction is already begun on this Session."
            )
        self._facade.in_transaction = True
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        try:
            if exc_type is None:
                self._facade.session.commit()
            else:
                self._facade.session.rollback()
        finally:
            self._facade.in_transaction = False


class AsyncAuthSessionFacade:
    """Wrap synchronous in-memory SQLite Session and track autobegin state."""

    def __init__(self, session: Session) -> None:
        self.session = session
        self.in_transaction = False
        self.closed = False

    def add(self, value) -> None:
        self.in_transaction = True
        self.session.add(value)

    def get_bind(self):
        return self.session.get_bind()

    async def execute(self, statement):
        self.in_transaction = True
        return self.session.execute(statement)

    async def scalar(self, statement):
        self.in_transaction = True
        return self.session.scalar(statement)

    async def scalars(self, statement):
        self.in_transaction = True
        return self.session.scalars(statement)

    def begin(self) -> _TransactionContext:
        return _TransactionContext(self)

    async def flush(self) -> None:
        self.session.flush()

    async def refresh(self, instance) -> None:
        self.session.refresh(instance)

    async def commit(self) -> None:
        self.session.commit()
        self.in_transaction = False

    async def rollback(self) -> None:
        self.session.rollback()
        self.in_transaction = False

    def close(self) -> None:
        self.closed = True
        self.session.close()


class AuthModuleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        User.__table__.create(self.engine)
        ChatThread.__table__.create(self.engine)
        self.db_session = Session(self.engine, expire_on_commit=False)
        self.async_facade = AsyncAuthSessionFacade(self.db_session)
        self.auth_sessions: list[AsyncAuthSessionFacade] = []

        app = FastAPI()
        app.state.agent = SimpleNamespace(checkpointer=None)

        @app.exception_handler(ApplicationError)
        async def handle_application_error(request, exc):
            return JSONResponse(
                status_code=exc.status_code,
                content={"code": exc.code, "message": exc.message},
            )

        app.include_router(auth_router)
        app.include_router(chat_router)
        app.include_router(chat_thread_router)
        app.include_router(insurance_plan_router)
        app.include_router(human_ticket_router)

        async def override_get_session():
            biz_session = AsyncAuthSessionFacade(Session(self.engine, expire_on_commit=False))
            try:
                yield biz_session
            finally:
                biz_session.close()

        @asynccontextmanager
        async def auth_session_factory():
            auth_session = AsyncAuthSessionFacade(Session(self.engine, expire_on_commit=False))
            self.auth_sessions.append(auth_session)
            try:
                yield auth_session
            finally:
                auth_session.close()

        app.dependency_overrides[get_session] = override_get_session
        app.dependency_overrides[get_auth_session_factory] = lambda: auth_session_factory
        self.client = self.enterContext(TestClient(app))
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.db_session.close)

    def test_register_login_and_get_me_flow(self) -> None:
        reg = self.client.post(
            "/api/v1/auth/register",
            json={
                "username": "alice_01",
                "email": "Alice@Example.com",
                "password": "secret-password",
                "display_name": "Alice",
            },
        )
        self.assertEqual(reg.status_code, 200)
        reg_body = reg.json()
        self.assertEqual(reg_body["token_type"], "bearer")
        self.assertGreater(reg_body["expires_in"], 0)
        self.assertEqual(reg_body["user"]["username"], "alice_01")
        self.assertEqual(reg_body["user"]["email"], "alice@example.com")
        self.assertEqual(reg_body["user"]["display_name"], "Alice")
        self.assertNotIn("password_hash", reg_body["user"])

        # 用户对象的 repr 必须脱敏 password_hash
        user_row = self.db_session.get(User, reg_body["user"]["id"])
        self.assertIsNotNone(user_row)
        self.assertIn("password_hash='[MASKED]'", repr(user_row))
        self.assertNotIn(user_row.password_hash, repr(user_row))

        # 重复用户名与大小写变体邮箱均返回 409
        dup_username = self.client.post(
            "/api/v1/auth/register",
            json={
                "username": "alice_01",
                "email": "other@example.com",
                "password": "secret-password",
            },
        )
        self.assertEqual(dup_username.status_code, 409)
        self.assertEqual(dup_username.json()["code"], "USER_ALREADY_EXISTS")

        dup_email = self.client.post(
            "/api/v1/auth/register",
            json={
                "username": "alice_02",
                "email": "ALICE@EXAMPLE.COM",
                "password": "secret-password",
            },
        )
        self.assertEqual(dup_email.status_code, 409)

        # 使用邮箱大小写不敏感登录
        login_by_email = self.client.post(
            "/api/v1/auth/login",
            json={"account": "ALICE@example.com", "password": "secret-password"},
        )
        self.assertEqual(login_by_email.status_code, 200)
        token = login_by_email.json()["access_token"]

        # 携带 Bearer Token 访问 /auth/me
        me = self.client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(me.status_code, 200)
        self.assertEqual(me.json()["id"], reg_body["user"]["id"])
        self.assertEqual(me.json()["username"], "alice_01")

        # 支持中文或短用户名注册，但拒绝纯空白用户名
        cn_reg = self.client.post(
            "/api/v1/auth/register",
            json={
                "username": " 张三 ",
                "email": "zhangsan@example.com",
                "password": "secret-password",
            },
        )
        self.assertEqual(cn_reg.status_code, 200)
        self.assertEqual(cn_reg.json()["user"]["username"], "张三")

        blank_reg = self.client.post(
            "/api/v1/auth/register",
            json={
                "username": "   ",
                "email": "blank@example.com",
                "password": "secret-password",
            },
        )
        self.assertEqual(blank_reg.status_code, 422)

    def test_registration_rejects_username_email_cross_collisions(self) -> None:
        self.db_session.add(User(
            username="reserved@example.com", email="owner@example.com",
            password_hash=hash_password("owner-password"), status="active",
        ))
        self.db_session.commit()
        for username, email in (
            ("other_user", "RESERVED@example.com"),
            ("OWNER@EXAMPLE.COM", "unrelated@example.com"),
        ):
            with self.subTest(username=username, email=email):
                response = self.client.post(
                    "/api/v1/auth/register",
                    json={"username": username, "email": email, "password": "new-password"},
                )
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.json()["code"], "USER_ALREADY_EXISTS")

    def test_legacy_ambiguous_login_requires_explicit_identifier_type(self) -> None:
        # Simulate existing accounts without rewriting either owner's identifier.
        shared_hash = hash_password("shared-password")
        username_owner = User(
            username="alice@example.com", email="first@example.com",
            password_hash=shared_hash, status="active",
        )
        email_owner = User(
            username="alice", email="alice@example.com",
            password_hash=shared_hash, status="active",
        )
        self.db_session.add_all([username_owner, email_owner])
        self.db_session.commit()
        automatic = self.client.post(
            "/api/v1/auth/login",
            json={"account": "alice@example.com", "password": "shared-password"},
        )
        self.assertEqual(automatic.status_code, 409)
        self.assertEqual(automatic.json()["code"], "AMBIGUOUS_LOGIN_ACCOUNT")
        for login_type, expected_id in (("username", username_owner.id), ("email", email_owner.id)):
            with self.subTest(login_type=login_type):
                response = self.client.post(
                    "/api/v1/auth/login",
                    json={
                        "account": "alice@example.com", "password": "shared-password",
                        "login_type": login_type,
                    },
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json()["user"]["id"], expected_id)

    def test_matching_username_and_email_for_same_user_is_not_ambiguous(self) -> None:
        registered = self.client.post(
            "/api/v1/auth/register",
            json={
                "username": "same@example.com", "email": "same@example.com",
                "password": "same-password",
            },
        )
        self.assertEqual(registered.status_code, 200)
        response = self.client.post(
            "/api/v1/auth/login",
            json={"account": "same@example.com", "password": "same-password"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["user"]["id"], registered.json()["user"]["id"])

    def test_login_rejects_unknown_identifier_type(self) -> None:
        response = self.client.post(
            "/api/v1/auth/login",
            json={"account": "alice", "password": "password", "login_type": "guess"},
        )
        self.assertEqual(response.status_code, 422)

    def test_login_validation_errors_and_placeholder_hash_rejection(self) -> None:
        # 模拟 SQL 种子用户里的占位符哈希，应安全拒绝而不是抛异常
        demo_user = User(
            username="demo",
            email="demo@example.com",
            password_hash="$2a$12$demo.password.hash.placeholder",
            display_name="演示用户",
            status="active",
        )
        inactive_user = User(
            username="locked_user",
            email="locked@example.com",
            password_hash=hash_password("pass1234"),
            display_name="停用用户",
            status="inactive",
        )
        self.db_session.add_all([demo_user, inactive_user])
        self.db_session.commit()

        self.assertFalse(verify_password("123456", demo_user.password_hash))

        placeholder_res = self.client.post(
            "/api/v1/auth/login",
            json={"account": "demo", "password": "123456"},
        )
        self.assertEqual(placeholder_res.status_code, 401)
        self.assertEqual(placeholder_res.json()["code"], "INVALID_CREDENTIALS")

        wrong_pw = self.client.post(
            "/api/v1/auth/login",
            json={"account": "locked_user", "password": "wrong"},
        )
        self.assertEqual(wrong_pw.status_code, 401)

        inactive_res = self.client.post(
            "/api/v1/auth/login",
            json={"account": "locked_user", "password": "pass1234"},
        )
        self.assertEqual(inactive_res.status_code, 403)
        self.assertEqual(inactive_res.json()["code"], "USER_INACTIVE")

    def test_protected_routes_reject_missing_token_and_forged_x_user_id(self) -> None:
        thread_id = str(uuid4())
        plan_id = str(uuid4())
        cases = [
            ("GET", "/api/v1/auth/me", None),
            ("GET", "/api/v1/chat-threads", None),
            ("GET", "/api/v1/human-tickets", None),
            ("GET", f"/api/v1/insurance-plans/{plan_id}", None),
            ("POST", "/api/v1/chat", {"thread_id": thread_id, "message": "hello"}),
        ]
        for method, path, payload in cases:
            with self.subTest(method=method, path=path):
                response = self.client.request(
                    method,
                    path,
                    headers={"x-user-id": "1"},
                    json=payload,
                )
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.json()["code"], "UNAUTHORIZED")

    def test_expired_tampered_and_inactive_tokens_are_rejected(self) -> None:
        user = User(
            username="bob",
            email="bob@example.com",
            password_hash=hash_password("bob-pass"),
            display_name="Bob",
            status="active",
        )
        self.db_session.add(user)
        self.db_session.commit()

        valid_token, _ = create_access_token(user.id)
        expired_token, _ = create_access_token(user.id, expires_minutes=-5)
        tampered_token = valid_token[:-4] + ("aaaa" if valid_token[-4:] != "aaaa" else "bbbb")

        for bad_token in (expired_token, tampered_token, "not-a-jwt"):
            res = self.client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {bad_token}"},
            )
            self.assertEqual(res.status_code, 401)
            self.assertEqual(res.json()["code"], "UNAUTHORIZED")

        # 账号被停用后，原有未过期 token 也应立即失效
        user.status = "inactive"
        self.db_session.commit()
        revoked = self.client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {valid_token}"},
        )
        self.assertEqual(revoked.status_code, 401)

    def test_real_bearer_token_populates_user_id_on_business_route(self) -> None:
        reg = self.client.post(
            "/api/v1/auth/register",
            json={
                "username": "carol",
                "email": "carol@example.com",
                "password": "carol-password",
            },
        )
        self.assertEqual(reg.status_code, 200)
        body = reg.json()
        token = body["access_token"]
        user_id = body["user"]["id"]

        # 伪造 x-user-id=999 时，服务端仍必须使用 JWT 中的真实 user_id
        from app.modules.chat_thread.router import get_service

        fake_service = AsyncMock()
        fake_service.list_by_user = AsyncMock(return_value=[])
        self.client.app.dependency_overrides[get_service] = lambda: fake_service

        res = self.client.get(
            "/api/v1/chat-threads",
            headers={
                "Authorization": f"Bearer {token}",
                "x-user-id": "999",
            },
        )
        self.assertEqual(res.status_code, 200)
        fake_service.list_by_user.assert_awaited_once_with(user_id)

    def test_create_chat_thread_with_real_auth_does_not_conflict_with_session_begin(self) -> None:
        reg = self.client.post(
            "/api/v1/auth/register",
            json={
                "username": "thread_owner",
                "email": "thread@example.com",
                "password": "secret-password",
            },
        )
        self.assertEqual(reg.status_code, 200)
        token = reg.json()["access_token"]

        created = self.client.post(
            "/api/v1/chat-threads",
            headers={"Authorization": f"Bearer {token}"},
            json={"title": "保险咨询"},
        )
        self.assertEqual(created.status_code, 200)
        self.assertEqual(created.json()["title"], "保险咨询")
        # 鉴权独立短会话应在进入路由业务前就已关闭归还
        self.assertTrue(self.auth_sessions)
        self.assertTrue(all(session.closed for session in self.auth_sessions))

        listed = self.client.get(
            "/api/v1/chat-threads",
            headers={"Authorization": f"Bearer {token}"},
        )
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(len(listed.json()), 1)

    def test_production_mode_requires_explicit_jwt_secret(self) -> None:
        with (
            patch.object(settings.app, "debug", False),
            patch.object(settings.auth, "jwt_secret_key", None),
        ):
            with self.assertRaisesRegex(RuntimeError, "JWT_SECRET_KEY"):
                get_jwt_secret()

    def test_logout_increments_token_version_and_revokes_existing_tokens(self) -> None:
        reg = self.client.post(
            "/api/v1/auth/register",
            json={
                "username": "logout_user",
                "email": "logout@example.com",
                "password": "secret-password",
            },
        )
        self.assertEqual(reg.status_code, 200)
        token = reg.json()["access_token"]

        me_before = self.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(me_before.status_code, 200)

        out = self.client.post("/api/v1/auth/logout", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(out.status_code, 204)

        me_after = self.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
        self.assertEqual(me_after.status_code, 401)

        relogin = self.client.post(
            "/api/v1/auth/login",
            json={"account": "logout_user", "password": "secret-password"},
        )
        self.assertEqual(relogin.status_code, 200)
        new_token = relogin.json()["access_token"]
        me_relogin = self.client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {new_token}"})
        self.assertEqual(me_relogin.status_code, 200)

    def test_auth_login_rate_limit_blocks_excessive_attempts(self) -> None:
        with patch.object(settings.rate_limit, "login_per_minute", 2):
            for _ in range(2):
                res = self.client.post(
                    "/api/v1/auth/login",
                    json={"account": "nonexistent", "password": "bad-password"},
                )
                self.assertEqual(res.status_code, 401)
            blocked = self.client.post(
                "/api/v1/auth/login",
                json={"account": "nonexistent", "password": "bad-password"},
            )
            self.assertEqual(blocked.status_code, 429)
            self.assertIn("retry-after", {k.lower() for k in blocked.headers})

    def test_claim_and_sqlite_schema_include_synced_columns(self) -> None:
        from sqlalchemy import create_engine, inspect
        from app.modules.claim.models import Claim
        from tests.helpers.sqlite_schema import create_sqlite_tables

        self.assertIn("legacy_amount", Claim.__table__.c)
        self.assertIn("token_version", User.__table__.c)
        mem_engine = create_engine("sqlite+pysqlite:///:memory:")
        self.addCleanup(mem_engine.dispose)
        with mem_engine.begin() as conn:
            create_sqlite_tables(conn)
            inspector = inspect(conn)
            self.assertIn("legacy_amount", {c["name"] for c in inspector.get_columns("claims")})
            self.assertIn("token_version", {c["name"] for c in inspector.get_columns("users")})
            self.assertTrue(inspector.has_table("parent_chunks"))
            self.assertTrue(inspector.has_table("rag_ingestion_manifest"))

    def test_security_removes_unversioned_decode_helper(self) -> None:
        from app.modules.auth import security

        self.assertFalse(hasattr(security, "decode_access_token"))

    def test_rate_limiter_ignores_untrusted_xff_and_parses_trusted_proxy_right_to_left(self) -> None:
        from app.core.config import RateLimitSettings
        from app.core.rate_limit import client_ip_from_request

        def make_req(peer: str, xff: str | None = None, x_real_ip: str | None = None):
            headers = {}
            if xff is not None:
                headers["x-forwarded-for"] = xff
            if x_real_ip is not None:
                headers["x-real-ip"] = x_real_ip
            return SimpleNamespace(
                client=SimpleNamespace(host=peer),
                headers=headers,
            )

        # 默认无可信代理配置：彻底忽略伪造 X-Forwarded-For / X-Real-IP
        with patch.object(settings.rate_limit, "trusted_proxies", []):
            self.assertEqual(
                client_ip_from_request(make_req("203.0.113.9", "1.2.3.4", "5.6.7.8")),
                "203.0.113.9",
            )
            # 不同伪造 X-Forwarded-For 依然击中同一限流桶
            with patch.object(settings.rate_limit, "login_per_minute", 2):
                for idx in range(2):
                    res = self.client.post(
                        "/api/v1/auth/login",
                        headers={"X-Forwarded-For": f"10.0.0.{idx + 1}"},
                        json={"account": "nonexistent", "password": "bad-password"},
                    )
                    self.assertEqual(res.status_code, 401)
                blocked = self.client.post(
                    "/api/v1/auth/login",
                    headers={"X-Forwarded-For": "198.51.100.88"},
                    json={"account": "nonexistent", "password": "bad-password"},
                )
                self.assertEqual(blocked.status_code, 429)

        # 配置可信代理网段后：非代理直连不采信 XFF；可信代理从右向左剥离可信跳提取真实客户端 IP
        parsed = RateLimitSettings(RATE_LIMIT_TRUSTED_PROXIES="172.16.0.0/12, 127.0.0.1")
        self.assertEqual(parsed.trusted_proxies, ["172.16.0.0/12", "127.0.0.1"])
        with patch.object(settings.rate_limit, "trusted_proxies", parsed.trusted_proxies):
            self.assertEqual(
                client_ip_from_request(make_req("203.0.113.9", "9.9.9.9")),
                "203.0.113.9",
            )
            self.assertEqual(
                client_ip_from_request(make_req("172.18.0.5", "9.9.9.9, 198.51.100.77, 127.0.0.1")),
                "198.51.100.77",
            )
            self.assertEqual(
                client_ip_from_request(make_req("172.18.0.5", None, "198.51.100.88")),
                "198.51.100.88",
            )


if __name__ == "__main__":
    unittest.main()
