"""Offline router and persistence tests for insurance plan endpoints."""

from contextlib import asynccontextmanager
import unittest
from uuid import uuid4

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.core.exceptions import ApplicationError
from app.modules.auth.dependencies import get_current_user_id
from app.modules.insurance_plan.router import (
    get_insurance_plan_service,
    router,
)
from app.modules.insurance_plan.service import InsurancePlanService


class AsyncSessionFacade:
    """Run real SQLAlchemy queries against an in-memory SQLite transaction."""

    def __init__(self, session: Session):
        self.session = session
        self.fail_commit = False
        self.commit_calls = 0
        self.rollback_calls = 0

    async def execute(self, statement):
        return self.session.execute(statement)

    async def scalar(self, statement):
        return self.session.scalar(statement)

    async def scalars(self, statement):
        return self.session.scalars(statement)

    async def flush(self):
        self.session.flush()

    def add(self, instance):
        self.session.add(instance)

    def add_all(self, instances):
        self.session.add_all(instances)

    async def commit(self):
        self.commit_calls += 1
        if self.fail_commit:
            raise RuntimeError("injected commit failure")
        self.session.commit()

    async def rollback(self):
        self.rollback_calls += 1
        self.session.rollback()

    @asynccontextmanager
    async def begin(self):
        try:
            yield self
            await self.commit()
        except BaseException:
            await self.rollback()
            raise


class InsurancePlanRouterTests(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite+pysqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )

        @event.listens_for(self.engine, "connect")
        def enable_fk(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")

        self.owner = 11
        self.other_user = 22
        self.plan_id = uuid4()
        self.other_plan_id = uuid4()
        self.item_1 = uuid4()
        self.item_2 = uuid4()
        self.other_item = uuid4()

        with self.engine.begin() as connection:
            connection.exec_driver_sql("""
                CREATE TABLE products (
                    id BIGINT PRIMARY KEY,
                    name VARCHAR(200) NOT NULL,
                    clause_name VARCHAR(300) NOT NULL,
                    category VARCHAR(50) NOT NULL,
                    insurer VARCHAR(120) NOT NULL,
                    image_url TEXT,
                    description TEXT,
                    min_premium NUMERIC(14,2),
                    max_premium NUMERIC(14,2),
                    target_group VARCHAR(300),
                    highlights TEXT,
                    status VARCHAR(30) NOT NULL,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
                )
            """)
            connection.exec_driver_sql("""
                CREATE TABLE insurance_plans (
                    id CHAR(32) PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    plan_name VARCHAR(120) NOT NULL,
                    summary TEXT,
                    insured_profile JSON NOT NULL DEFAULT '{}',
                    annual_premium_budget NUMERIC(14,2),
                    status VARCHAR(30) NOT NULL,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
                )
            """)
            connection.exec_driver_sql("""
                CREATE TABLE insurance_plan_items (
                    id CHAR(32) PRIMARY KEY,
                    plan_id CHAR(32) NOT NULL
                        REFERENCES insurance_plans(id) ON DELETE CASCADE,
                    product_id BIGINT NOT NULL REFERENCES products(id),
                    priority INTEGER NOT NULL,
                    recommendation_reason TEXT,
                    annual_premium_budget NUMERIC(14,2),
                    status VARCHAR(30) NOT NULL,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
                )
            """)
            connection.exec_driver_sql("""
                CREATE TABLE orders (
                    id CHAR(32) PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    thread_id CHAR(32),
                    order_number VARCHAR(40) NOT NULL UNIQUE,
                    confirmation_id VARCHAR(60) UNIQUE,
                    idempotency_key VARCHAR(160) UNIQUE,
                    idempotency_fingerprint VARCHAR(64),
                    items JSON NOT NULL,
                    quote_ids JSON NOT NULL,
                    total_premium NUMERIC(14,2) NOT NULL,
                    recommendation_snapshot JSON,
                    status VARCHAR(30) NOT NULL,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
                )
            """)
            connection.exec_driver_sql("""
                CREATE TABLE policies (
                    id CHAR(32) PRIMARY KEY,
                    user_id BIGINT NOT NULL,
                    product_id BIGINT NOT NULL REFERENCES products(id),
                    policy_number VARCHAR(60) NOT NULL UNIQUE,
                    status VARCHAR(20) NOT NULL,
                    effective_at DATETIME NOT NULL,
                    expires_at DATETIME,
                    application_no VARCHAR(60) UNIQUE,
                    holder_name VARCHAR(80),
                    insured_name VARCHAR(80),
                    insured_id_no_masked VARCHAR(40),
                    insured_phone VARCHAR(40),
                    coverage_amount NUMERIC(14,2),
                    premium_amount NUMERIC(14,2),
                    payment_frequency VARCHAR(30),
                    beneficiary JSON,
                    policy_snapshot JSON,
                    coverage_snapshot JSON,
                    paid_at DATETIME,
                    issued_at DATETIME,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
                )
            """)
            connection.execute(text("""
                INSERT INTO products (id, name, clause_name, category, insurer, status)
                VALUES
                    (1, '医疗险A', 'a.pdf', 'medical', '保险A', 'active'),
                    (2, '重疾险B', 'b.pdf', 'critical_illness', '保险B', 'active')
            """))
            connection.execute(text("""
                INSERT INTO insurance_plans
                    (id, user_id, plan_name, summary, insured_profile, annual_premium_budget, status)
                VALUES
                    (:p1, :u1, '家庭基础保障', '医疗+重疾', '{"age": 30}', 3000.00, 'uninsured'),
                    (:p2, :u2, '他人方案', '不该读到', '{"age": 40}', 1000.00, 'uninsured')
            """), {
                "p1": self.plan_id.hex,
                "u1": self.owner,
                "p2": self.other_plan_id.hex,
                "u2": self.other_user,
            })
            connection.execute(text("""
                INSERT INTO insurance_plan_items
                    (id, plan_id, product_id, priority, recommendation_reason, annual_premium_budget, status)
                VALUES
                    (:i2, :p1, 2, 2, '重疾兜底', 2400.00, 'uninsured'),
                    (:i1, :p1, 1, 1, '住院医疗', 600.00, 'uninsured'),
                    (:i3, :p2, 1, 1, '他人项', 1000.00, 'uninsured')
            """), {
                "i1": self.item_1.hex,
                "i2": self.item_2.hex,
                "i3": self.other_item.hex,
                "p1": self.plan_id.hex,
                "p2": self.other_plan_id.hex,
            })

        self.session = AsyncSessionFacade(Session(self.engine, expire_on_commit=False))
        app = FastAPI()
        app.include_router(router)

        @app.exception_handler(ApplicationError)
        async def handle_application_error(request, exc):
            return JSONResponse(
                status_code=exc.status_code,
                content={"code": exc.code, "message": exc.message},
            )

        app.dependency_overrides[get_insurance_plan_service] = (
            lambda: InsurancePlanService(self.session)
        )
        app.dependency_overrides[get_current_user_id] = lambda: self.owner
        self.client = self.enterContext(TestClient(app))
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.session.session.close)

    def test_list_plans_returns_only_owned_plans(self):
        response = self.client.get("/api/v1/insurance-plans")
        self.assertEqual(response.status_code, 200)
        plans = response.json()
        self.assertEqual(len(plans), 1)
        self.assertEqual(plans[0]["id"], str(self.plan_id))
        self.assertEqual(plans[0]["plan_name"], "家庭基础保障")
        self.assertEqual([item["priority"] for item in plans[0]["items"]], [1, 2])

    def test_delete_plan_deletes_uninsured_and_rejects_foreign_or_missing(self):
        for target_id in (self.other_plan_id, uuid4()):
            missing = self.client.delete(f"/api/v1/insurance-plans/{target_id}")
            self.assertEqual(missing.status_code, 404)
            self.assertEqual(missing.json()["code"], "INSURANCE_PLAN_NOT_FOUND")

        deleted = self.client.delete(f"/api/v1/insurance-plans/{self.plan_id}")
        self.assertEqual(deleted.status_code, 204)
        self.assertEqual(self.client.get("/api/v1/insurance-plans").json(), [])
        self.assertEqual(
            self.client.get(f"/api/v1/insurance-plans/{self.plan_id}").status_code,
            404,
        )

    def test_delete_plan_rejects_applying_and_insured_plans(self):
        # 1. 部分投保（applying）禁止删除
        self.client.patch(
            f"/api/v1/insurance-plans/{self.plan_id}/items/{self.item_1}/insured",
        )
        applying_res = self.client.delete(f"/api/v1/insurance-plans/{self.plan_id}")
        self.assertEqual(applying_res.status_code, 409)
        self.assertEqual(applying_res.json()["code"], "INSURANCE_PLAN_NOT_DELETABLE")

        # 2. 全部投保（insured）同样禁止删除
        self.client.patch(
            f"/api/v1/insurance-plans/{self.plan_id}/items/{self.item_2}/insured",
        )
        insured_res = self.client.delete(f"/api/v1/insurance-plans/{self.plan_id}")
        self.assertEqual(insured_res.status_code, 409)
        self.assertEqual(insured_res.json()["code"], "INSURANCE_PLAN_NOT_DELETABLE")

        still_exists = self.client.get(f"/api/v1/insurance-plans/{self.plan_id}")
        self.assertEqual(still_exists.status_code, 200)
        self.assertEqual(still_exists.json()["status"], "insured")

    def test_get_plan_returns_owned_plan_and_rejects_foreign_or_missing(self):
        response = self.client.get(
            f"/api/v1/insurance-plans/{self.plan_id}",
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["id"], str(self.plan_id))
        self.assertEqual(body["status"], "uninsured")
        self.assertEqual([item["priority"] for item in body["items"]], [1, 2])
        self.assertEqual(body["items"][0]["product_name"], "医疗险A")

        for target_id in (self.other_plan_id, uuid4()):
            missing = self.client.get(
                f"/api/v1/insurance-plans/{target_id}",
            )
            self.assertEqual(missing.status_code, 404)
            self.assertEqual(missing.json()["code"], "INSURANCE_PLAN_NOT_FOUND")

        invalid = self.client.get(
            "/api/v1/insurance-plans/not-a-uuid",
        )
        self.assertEqual(invalid.status_code, 422)

    def test_mark_item_insured_transitions_plan_from_applying_to_insured(self):
        # 1. 仅第一项投保：方案状态流转为 applying
        first = self.client.patch(
            f"/api/v1/insurance-plans/{self.plan_id}/items/{self.item_1}/insured",
        )
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["status"], "insured")

        plan_mid = self.client.get(
            f"/api/v1/insurance-plans/{self.plan_id}",
        ).json()
        self.assertEqual(plan_mid["status"], "applying")

        # 2. 第二项也投保：方案状态流转为 insured，且重复请求保持幂等
        for _ in range(2):
            second = self.client.patch(
                f"/api/v1/insurance-plans/{self.plan_id}/items/{self.item_2}/insured",
            )
            self.assertEqual(second.status_code, 200)
            self.assertEqual(second.json()["status"], "insured")

        plan_done = self.client.get(
            f"/api/v1/insurance-plans/{self.plan_id}",
        ).json()
        self.assertEqual(plan_done["status"], "insured")

    def test_mark_item_insured_rejects_foreign_plan_or_mismatched_item(self):
        foreign_plan = self.client.patch(
            f"/api/v1/insurance-plans/{self.other_plan_id}/items/{self.other_item}/insured",
        )
        self.assertEqual(foreign_plan.status_code, 404)
        self.assertEqual(foreign_plan.json()["code"], "INSURANCE_PLAN_NOT_FOUND")

        wrong_item = self.client.patch(
            f"/api/v1/insurance-plans/{self.plan_id}/items/{self.other_item}/insured",
        )
        self.assertEqual(wrong_item.status_code, 404)
        self.assertEqual(wrong_item.json()["code"], "INSURANCE_PLAN_ITEM_NOT_FOUND")
        self.assertEqual(self.session.rollback_calls, 2)

    def test_mark_item_insured_rolls_back_on_commit_failure(self):
        self.session.fail_commit = True
        with self.assertRaisesRegex(RuntimeError, "injected commit failure"):
            self.client.patch(
                f"/api/v1/insurance-plans/{self.plan_id}/items/{self.item_1}/insured",
            )
        self.assertEqual(self.session.rollback_calls, 1)
        plan = self.client.get(
            f"/api/v1/insurance-plans/{self.plan_id}",
        ).json()
        self.assertEqual(plan["status"], "uninsured")
        self.assertEqual(plan["items"][0]["status"], "uninsured")


if __name__ == "__main__":
    unittest.main()
