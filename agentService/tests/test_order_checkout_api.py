"""Offline tests for underwriting, quote-backed order checkout, mock payment, and policy issuance."""

import asyncio
import hashlib
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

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
    router as plan_router,
)
from app.modules.insurance_plan.schemas import InsurancePlanDelete
from app.modules.insurance_plan.service import InsurancePlanService
from app.modules.order.router import get_order_service, router as order_router
from app.modules.order.schemas import OrderCreate
from app.modules.order.service import OrderService
from app.modules.order.exceptions import InvalidOrderQuoteError
from app.modules.order.underwriting import compute_policy_expiry
from app.modules.policy.router import get_policy_service, router as policy_router
from app.modules.policy.service import PolicyService
from app.modules.pricing.router import get_pricing_service, router as pricing_router
from app.modules.pricing.service import PricingService


class AsyncSessionFacade:
    def __init__(self, session: Session):
        self.session = session

    async def execute(self, statement):
        return self.session.execute(statement)

    async def scalar(self, statement):
        return self.session.scalar(statement)

    async def scalars(self, statement):
        return self.session.scalars(statement)

    def add(self, instance):
        self.session.add(instance)

    def add_all(self, instances):
        self.session.add_all(instances)

    async def flush(self):
        self.session.flush()

    async def refresh(self, instance):
        self.session.refresh(instance)

    async def commit(self):
        self.session.commit()

    async def rollback(self):
        self.session.rollback()


def _cn_id_for_age(age: int, gender: str = "female") -> str:
    birth_year = datetime.now(timezone(timedelta(hours=8))).year - age
    stem = f"110101{birth_year:04d}0101{123 if gender == 'male' else 124}"
    weights = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
    check = "10X98765432"[sum(int(digit) * weight for digit, weight in zip(stem, weights)) % 11]
    return stem + check


class OrderCheckoutApiTests(unittest.TestCase):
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
        self.current_user = self.owner
        self.plan_id = uuid4()
        self.item_id = uuid4()

        with self.engine.begin() as connection:
            connection.exec_driver_sql("CREATE TABLE users (id BIGINT PRIMARY KEY, username VARCHAR(80) NOT NULL)")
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
                CREATE TABLE product_pricing_schemas (
                    id CHAR(32) PRIMARY KEY,
                    product_id BIGINT NOT NULL REFERENCES products(id),
                    scenario VARCHAR(80) NOT NULL,
                    schema_version VARCHAR(80) NOT NULL,
                    schema_json JSON NOT NULL,
                    schema_hash VARCHAR(64),
                    status VARCHAR(20) NOT NULL,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
                    activated_at DATETIME
                )
            """)
            connection.exec_driver_sql("""
                CREATE TABLE insurer_api_adapters (
                    id CHAR(32) PRIMARY KEY,
                    insurer_code VARCHAR(80) NOT NULL UNIQUE,
                    adapter_type VARCHAR(40) NOT NULL,
                    adapter_name VARCHAR(120) NOT NULL,
                    base_url VARCHAR(500),
                    auth_type VARCHAR(40) NOT NULL DEFAULT 'none',
                    config JSON NOT NULL DEFAULT '{}',
                    status VARCHAR(20) NOT NULL,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
                )
            """)
            connection.exec_driver_sql("""
                CREATE TABLE product_pricing_bindings (
                    id CHAR(32) PRIMARY KEY,
                    product_id BIGINT NOT NULL REFERENCES products(id),
                    pricing_schema_id CHAR(32) NOT NULL REFERENCES product_pricing_schemas(id),
                    adapter_id CHAR(32) NOT NULL REFERENCES insurer_api_adapters(id),
                    external_product_code VARCHAR(120) NOT NULL,
                    api_code VARCHAR(120) NOT NULL,
                    field_mapping JSON NOT NULL DEFAULT '{}',
                    response_mapping JSON NOT NULL DEFAULT '{}',
                    mock_config JSON NOT NULL DEFAULT '{}',
                    status VARCHAR(20) NOT NULL,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
                )
            """)
            connection.exec_driver_sql("""
                CREATE TABLE rate_plans (
                    id CHAR(32) PRIMARY KEY,
                    product_id BIGINT NOT NULL REFERENCES products(id),
                    plan_code VARCHAR(80) NOT NULL,
                    plan_name VARCHAR(200) NOT NULL,
                    rate_type VARCHAR(50) NOT NULL,
                    currency VARCHAR(10) NOT NULL DEFAULT 'CNY',
                    required_params JSON NOT NULL DEFAULT '[]',
                    optional_params JSON NOT NULL DEFAULT '[]',
                    status VARCHAR(20) NOT NULL,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
                )
            """)
            connection.exec_driver_sql("""
                CREATE TABLE rate_table_items (
                    id CHAR(32) PRIMARY KEY,
                    rate_file_id CHAR(32),
                    product_id BIGINT NOT NULL REFERENCES products(id),
                    plan_code VARCHAR(80) NOT NULL,
                    rate_type VARCHAR(50) NOT NULL,
                    age_min INT,
                    age_max INT,
                    gender VARCHAR(20) NOT NULL DEFAULT 'all',
                    occupation_class VARCHAR(20) NOT NULL DEFAULT 'all',
                    social_security VARCHAR(20) NOT NULL DEFAULT 'all',
                    payment_period VARCHAR(50),
                    coverage_period VARCHAR(50),
                    coverage_amount NUMERIC(14,2),
                    deductible NUMERIC(14,2),
                    dimensions JSON NOT NULL DEFAULT '{}',
                    rate_value NUMERIC(18,6),
                    premium NUMERIC(14,2),
                    source_page INT,
                    source_table VARCHAR(200),
                    status VARCHAR(20) NOT NULL,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
                )
            """)
            connection.exec_driver_sql("""
                CREATE TABLE premium_quotes (
                    id CHAR(32) PRIMARY KEY,
                    user_id BIGINT REFERENCES users(id),
                    product_id BIGINT NOT NULL REFERENCES products(id),
                    request_params JSON NOT NULL,
                    result JSON NOT NULL,
                    total_premium NUMERIC(14,2) NOT NULL,
                    pricing_mode VARCHAR(30) NOT NULL,
                    expires_at DATETIME NOT NULL,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
                    pricing_schema_id CHAR(32),
                    schema_version VARCHAR(80),
                    adapter_id CHAR(32),
                    answers JSON,
                    external_request JSON,
                    external_response JSON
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
                    plan_id CHAR(32) NOT NULL REFERENCES insurance_plans(id) ON DELETE CASCADE,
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

            connection.exec_driver_sql("INSERT INTO users VALUES (11, 'owner'), (22, 'other')")
            connection.exec_driver_sql("""
                INSERT INTO products (id, name, clause_name, category, insurer, min_premium, target_group, status)
                VALUES
                (13, '康护一生2026重大疾病保险', 'p13.md', 'critical_illness', '安和人寿', 620.00, '28天-50周岁', 'active'),
                (16, '安心百万医疗险2026', 'p16.md', 'medical', '安和财险', 210.00, '30天-70周岁', 'active'),
                (19, '安和传世2026增额终身寿险', 'p19.md', 'life', '安和人寿', 5000.00, '30天-60周岁', 'active'),
                (20, '恒安福寿定期寿险B款', '恒安人寿恒安福寿定期寿险B款条款.md', 'life', '恒安人寿', 600.00, '18-60周岁', 'active')
            """)
            connection.execute(
                text("""
                    INSERT INTO insurance_plans (id, user_id, plan_name, summary, insured_profile, annual_premium_budget, status)
                    VALUES (:plan_id, :owner, '个人重疾计划', '终身保障', '{"age": 30}', 3500.00, 'uninsured')
                """),
                {"plan_id": self.plan_id.hex, "owner": self.owner},
            )
            connection.execute(
                text("""
                    INSERT INTO insurance_plan_items (id, plan_id, product_id, priority, recommendation_reason, annual_premium_budget, status)
                    VALUES (:item_id, :plan_id, 13, 1, '覆盖重疾大病支出', 3500.00, 'uninsured')
                """),
                {"item_id": self.item_id.hex, "plan_id": self.plan_id.hex},
            )

        self.db_session = Session(self.engine, expire_on_commit=False)
        self.facade = AsyncSessionFacade(self.db_session)

        app = FastAPI()

        @app.exception_handler(ApplicationError)
        async def handle_app_error(_, exc: ApplicationError):
            return JSONResponse(
                status_code=exc.status_code,
                content={"code": exc.code, "message": exc.message},
            )

        app.include_router(pricing_router)
        app.include_router(order_router)
        app.include_router(policy_router)
        app.include_router(plan_router)

        app.dependency_overrides[get_pricing_service] = lambda: PricingService(self.facade)
        app.dependency_overrides[get_order_service] = lambda: OrderService(self.facade)
        app.dependency_overrides[get_policy_service] = lambda: PolicyService(self.facade)
        app.dependency_overrides[get_insurance_plan_service] = lambda: InsurancePlanService(self.facade)
        app.dependency_overrides[get_current_user_id] = lambda: self.current_user
        self.client = TestClient(app)

    def tearDown(self):
        self.db_session.close()
        self.engine.dispose()

    def _create_quote(self, product_id: int = 16, age: int = 30, extra_answers: dict | None = None) -> dict:
        answers = {
            "plan_code": "standard" if product_id == 16 else "classic",
            "insured.age": age,
        }
        if product_id == 16:
            answers.update({
                "insured.social_security": "yes",
                "coverage.deductible": 10000,
                "coverage.coverage_amount": 1000000,
            })
        else:
            answers.update({
                "insured.gender": "female",
                "coverage.coverage_amount": 500000,
                "coverage.payment_period": "20y",
                "coverage.coverage_period": "lifetime",
            })
        if extra_answers:
            answers.update(extra_answers)
        res = self.client.post("/api/v1/quotes", json={"product_id": product_id, "answers": answers})
        self.assertEqual(res.status_code, 201, res.text)
        return res.json()

    def _checkout_payload(self, quote_id: str, age: int = 30, **overrides) -> dict:
        quote = self.client.get(f"/api/v1/quotes/{quote_id}").json()
        id_no = _cn_id_for_age(age, quote["answers"].get("insured.gender", "female"))
        base = {
            "quote_id": quote_id,
            "disclosures_accepted": True,
            "health_disclosure": {"has_abnormal": False, "abnormal_items": []},
            "holder": {"name": "林小安", "id_no": id_no, "phone": "13800138000"},
            "insured": {
                "relation_to_holder": "self",
                "name": "林小安",
                "id_no": id_no,
                "phone": "13800138000",
            },
            "beneficiary": {"type": "legal"},
        }
        base.update(overrides)
        return base

    def test_identity_gender_mismatch_rejects_checkout_before_order_creation(self):
        quote = self._create_quote(product_id=13, age=30)
        payload = self._checkout_payload(quote["id"], age=30)
        for party in ("holder", "insured"):
            payload[party]["id_no"] = _cn_id_for_age(30, "male")
        response = self.client.post("/api/v1/orders", json=payload)
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(response.json()["code"], "UNDERWRITING_REJECTED")
        self.assertEqual(self.db_session.scalar(text("SELECT count(*) FROM orders")), 0)

    def test_identity_gender_is_verified_without_saving_raw_id(self):
        quote = self._create_quote(product_id=13, age=30)
        payload = self._checkout_payload(quote["id"], age=30)
        response = self.client.post("/api/v1/orders", json=payload)
        self.assertEqual(response.status_code, 201, response.text)
        order = response.json()
        self.assertEqual(order["recommendation_snapshot"]["insured"].get("gender"), "female")
        self.assertEqual(order["recommendation_snapshot"]["insured"].get("gender_source"), "cn_id")
        self.assertNotIn(payload["insured"]["id_no"], json.dumps(order))
        self.assertEqual(self.client.post(f"/api/v1/orders/{order['id']}/pay").status_code, 200)

    def test_declared_gender_cannot_override_a_resident_identity(self):
        quote = self._create_quote(product_id=13, age=30)
        payload = self._checkout_payload(quote["id"], age=30)
        payload["insured"]["gender"] = "male"
        response = self.client.post("/api/v1/orders", json=payload)
        self.assertEqual(response.status_code, 422, response.text)

    def test_non_resident_identity_requires_a_matching_declared_gender_for_gendered_quote(self):
        quote = self._create_quote(product_id=13, age=30)
        payload = self._checkout_payload(quote["id"], age=30)
        for party in ("holder", "insured"):
            payload[party]["id_no"] = "PASS123456"
        year = datetime.now(timezone(timedelta(hours=8))).year - 30
        payload["insured"]["birth_date"] = f"{year}-01-01"
        for gender in (None, "male"):
            with self.subTest(gender=gender):
                payload["insured"]["gender"] = gender
                response = self.client.post("/api/v1/orders", json=payload)
                self.assertEqual(response.status_code, 422, response.text)
        payload["insured"]["gender"] = "female"
        response = self.client.post("/api/v1/orders", json=payload)
        self.assertEqual(response.status_code, 201, response.text)
        order = response.json()
        self.assertEqual(order["recommendation_snapshot"]["insured"].get("gender"), "female")
        self.assertEqual(order["recommendation_snapshot"]["insured"].get("gender_source"), "declared")
        self.assertEqual(self.client.post(f"/api/v1/orders/{order['id']}/pay").status_code, 200)

    def test_unverified_or_inconsistent_pending_gender_cannot_issue_but_can_cancel(self):
        for change in (
            "json_remove(recommendation_snapshot, '$.insured.gender', '$.insured.gender_source')",
            "json_remove(recommendation_snapshot, '$.insured.gender_source')",
            "json_set(recommendation_snapshot, '$.insured.gender', 'male')",
            "json_set(recommendation_snapshot, '$.insured.id_no_masked', '110101********1234', '$.holder.id_no_masked', '110101********1234')",
        ):
            with self.subTest(change=change):
                quote = self._create_quote(product_id=13, age=30)
                response = self.client.post("/api/v1/orders", json=self._checkout_payload(quote["id"]))
                self.assertEqual(response.status_code, 201, response.text)
                order = response.json()
                self.db_session.execute(text(f"UPDATE orders SET recommendation_snapshot={change} WHERE id=:id"),
                                        {"id": UUID(order["id"]).hex})
                self.db_session.commit()
                self.db_session.expire_all()
                self._assert_rejected_payment(order)
                self.assertEqual(self.client.post(f"/api/v1/orders/{order['id']}/cancel").status_code, 200)

    def test_completed_order_replay_keeps_policy_when_legacy_gender_evidence_is_missing(self):
        quote = self._create_quote(product_id=13, age=30)
        order = self.client.post("/api/v1/orders", json=self._checkout_payload(quote["id"])).json()
        paid = self.client.post(f"/api/v1/orders/{order['id']}/pay")
        self.assertEqual(paid.status_code, 200, paid.text)
        self.db_session.execute(text("""UPDATE orders SET recommendation_snapshot=
            json_remove(recommendation_snapshot, '$.insured.gender', '$.insured.gender_source') WHERE id=:id"""),
                                {"id": UUID(order["id"]).hex})
        self.db_session.commit()
        self.db_session.expire_all()
        replay = self.client.post(f"/api/v1/orders/{order['id']}/pay")
        self.assertEqual(replay.status_code, 200, replay.text)
        self.assertEqual(replay.json()["policy"]["id"], paid.json()["policy"]["id"])

    def test_legacy_checkout_fingerprint_replays_when_gender_was_not_declared(self):
        quote = self._create_quote(product_id=13, age=30)
        payload = self._checkout_payload(quote["id"], client_request_id="legacy-gender-replay")
        order = self.client.post("/api/v1/orders", json=payload).json()
        legacy_data = OrderCreate.model_validate(payload).model_dump(mode="json", exclude={"client_request_id"})
        legacy_data["insured"].pop("gender", None)
        encoded = json.dumps({"user_id": self.owner, **legacy_data}, sort_keys=True, ensure_ascii=False)
        legacy_fingerprint = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
        self.db_session.execute(text("UPDATE orders SET idempotency_fingerprint=:fingerprint WHERE id=:id"),
                                {"fingerprint": legacy_fingerprint, "id": UUID(order["id"]).hex})
        self.db_session.commit()
        self.db_session.expire_all()
        replay = self.client.post("/api/v1/orders", json=payload)
        self.assertEqual(replay.status_code, 201, replay.text)
        self.assertEqual(replay.json()["id"], order["id"])

    def test_standalone_checkout_pay_and_idempotent_policy_issuance(self):
        quote = self._create_quote(product_id=13, age=30)
        payload = self._checkout_payload(
            quote["id"],
            age=30,
            client_request_id="req-standalone-001",
            beneficiary={"type": "designated", "name": "林大安", "relation": "配偶", "ratio": 100},
        )
        create_res = self.client.post("/api/v1/orders", json=payload)
        self.assertEqual(create_res.status_code, 201)
        order = create_res.json()
        self.assertEqual(order["status"], "pending_payment")
        self.assertEqual(order["quote_ids"], [quote["id"]])
        self.assertEqual(Decimal(order["total_premium"]), Decimal(quote["total_premium"]))

        # 幂等重放返回原订单
        replay = self.client.post("/api/v1/orders", json=payload)
        self.assertEqual(replay.status_code, 201)
        self.assertEqual(replay.json()["id"], order["id"])

        # 同幂等键改参数触发 409
        tampered = dict(payload, beneficiary={"type": "legal"})
        conflict = self.client.post("/api/v1/orders", json=tampered)
        self.assertEqual(conflict.status_code, 409)

        # 模拟支付确认并幂等签发保单（终身保障 expires_at 为空，证件号已脱敏）
        pay_res = self.client.post(f"/api/v1/orders/{order['id']}/pay")
        self.assertEqual(pay_res.status_code, 200)
        paid_data = pay_res.json()
        self.assertEqual(paid_data["order"]["status"], "completed")
        policy = paid_data["policy"]
        self.assertEqual(policy["status"], "active")
        self.assertEqual(policy["holder_name"], "林小安")
        self.assertEqual(policy["insured_name"], "林小安")
        self.assertIn("********", policy["insured_id_no_masked"])
        self.assertNotIn("01011234", policy["insured_id_no_masked"])
        self.assertEqual(policy["insured_phone"], "138****8000")
        self.assertEqual(Decimal(policy["coverage_amount"]), Decimal("500000"))
        self.assertEqual(policy["beneficiary"]["name"], "林大安")
        self.assertIsNone(policy["expires_at"])

        # 重复支付幂等返回同一保单，不重复建单
        pay_again = self.client.post(f"/api/v1/orders/{order['id']}/pay")
        self.assertEqual(pay_again.status_code, 200)
        self.assertEqual(pay_again.json()["policy"]["id"], policy["id"])
        self.assertEqual(len(self.client.get("/api/v1/policies").json()), 1)

        # 已完成订单禁止取消
        cancel_done = self.client.post(f"/api/v1/orders/{order['id']}/cancel")
        self.assertEqual(cancel_done.status_code, 409)

    def _plan_payload(self, product_id=13, item_id=None, **overrides):
        return self._checkout_payload(
            self._create_quote(product_id)["id"],
            plan_id=str(self.plan_id),
            plan_item_id=str(item_id or self.item_id),
            **overrides,
        )

    def _create_order(self, payload):
        response = self.client.post("/api/v1/orders", json=payload)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def _assert_plan(self, status, *item_statuses):
        response = self.client.get(f"/api/v1/insurance-plans/{self.plan_id}")
        self.assertEqual(response.status_code, 200, response.text)
        plan = response.json()
        self.assertEqual(plan["status"], status)
        self.assertEqual([item["status"] for item in plan["items"]], list(item_statuses))
        return plan["items"]

    def _replace_order_refs(self, order, item_refs, snapshot_refs, *, legacy=False):
        """模拟两个历史快照独立保存的关联编号，不改动试算或被保人信息。"""
        item = dict(order["items"][0])
        snapshot = dict(order["recommendation_snapshot"])
        for target, refs in ((item, item_refs), (snapshot, snapshot_refs)):
            target.pop("plan_id", None)
            target.pop("plan_item_id", None)
            target.update(refs)
        self.db_session.execute(text("""
            UPDATE orders SET items=:items, recommendation_snapshot=:snapshot WHERE id=:id
        """), {"items": json.dumps([item]), "snapshot": json.dumps(snapshot), "id": UUID(order["id"]).hex})
        if legacy:
            self.db_session.execute(text("UPDATE insurance_plans SET status='uninsured'"))
            self.db_session.execute(text("UPDATE insurance_plan_items SET status='uninsured'"))
        self.db_session.commit()

    def _assert_rejected_payment(self, order):
        url = f"/api/v1/orders/{order['id']}"
        denied = self.client.post(url + "/pay")
        self.assertEqual(denied.status_code, 422, denied.text)
        self.assertEqual(denied.json()["code"], "INVALID_ORDER_QUOTE")
        self.assertEqual(self.client.get(url).json()["status"], "pending_payment")
        self.assertEqual(self.client.get("/api/v1/policies").json(), [])

    def test_checkout_rejects_one_year_difference_and_rechecks_product_age(self):
        quote = self._create_quote(age=30)
        for age in (29, 31):
            with self.subTest(age=age):
                response = self.client.post('/api/v1/orders', json=self._checkout_payload(quote['id'], age))
                self.assertEqual(response.status_code, 422)
                self.assertEqual(response.json()['code'], 'UNDERWRITING_REJECTED')
        self.db_session.execute(text("UPDATE products SET target_group='0-17周岁' WHERE id=16"))
        self.db_session.commit()
        for original, actual_age in ((quote, 30), (self._create_quote(age=17), 18)):
            response = self.client.post('/api/v1/orders', json=self._checkout_payload(original['id'], actual_age))
            self.assertEqual(response.status_code, 422)
        self.assertEqual(self.client.get('/api/v1/orders').json(), [])

    def test_checkout_respects_minimum_days_even_when_quoted_age_is_zero(self):
        today = datetime.now(timezone(timedelta(hours=8))).date()
        quote = self._create_quote(age=0)
        for days, status in ((29, 422), (30, 201)):
            with self.subTest(days=days):
                payload = self._checkout_payload(quote['id'])
                payload['insured'].update(relation_to_holder='child', id_no='PASS123456',
                                          birth_date=(today - timedelta(days=days)).isoformat())
                response = self.client.post('/api/v1/orders', json=payload)
                self.assertEqual(response.status_code, status, response.text)

    def test_lifetime_and_term_life_periods_survive_quote_checkout_and_payment(self):
        for pid, term in ((19, 'lifetime'), (20, '30y')):
            with self.subTest(product=pid):
                schema = self.client.get(f'/api/v1/products/{pid}/pricing-schema').json()
                answers = schema['default_answers']
                self.assertIn('coverage.coverage_period', answers)
                if pid == 19:
                    self.assertEqual(answers['coverage.coverage_period'], 'lifetime')
                    answers['coverage.payment_period'] = '5y'
                else:
                    answers['coverage.coverage_period'] = term
                    answers['coverage.payment_period'] = term
                response = self.client.post('/api/v1/quotes', json={'product_id': pid, 'answers': answers})
                self.assertEqual(response.status_code, 201, response.text)
                order = self._create_order(self._checkout_payload(response.json()['id']))
                self.assertEqual(order['items'][0]['coverage_period'], term)
                paid = self.client.post(f"/api/v1/orders/{order['id']}/pay")
                self.assertEqual(paid.status_code, 200, paid.text)
                policy = paid.json()['policy']
                self.assertEqual(policy['coverage_snapshot']['coverage_period'], term)
                if pid == 19:
                    self.assertIsNone(policy['expires_at'])
                else:
                    start = datetime.fromisoformat(policy['effective_at'])
                    self.assertEqual(datetime.fromisoformat(policy['expires_at']).year, start.year + 30)

    def test_policy_expiry_uses_calendar_anniversaries_and_rejects_unknown_terms(self):
        start = datetime(2023, 7, 1, 10, tzinfo=timezone.utc)
        for term, year in (('1y', 2024), ('20y', 2043), ('to_70', 2063)):
            with self.subTest(period=term):
                self.assertEqual(compute_policy_expiry(start, {'coverage.coverage_period': term, 'insured.age': 30}),
                                 start.replace(year=year))
        self.assertEqual(compute_policy_expiry(datetime(2024, 2, 29), {'coverage.coverage_period': '1y'}),
                         datetime(2025, 2, 28))
        for answers in ({}, {'coverage.coverage_period': 'bad'}, {'coverage.coverage_period': 'to_70'},
                        {'coverage.coverage_period': 'to_70', 'insured.age': 70}):
            with self.subTest(answers=answers), self.assertRaises(InvalidOrderQuoteError):
                compute_policy_expiry(start, answers)

    def test_pending_checkout_protects_plan_until_payment_and_issues_once(self):
        payload = self._plan_payload()
        order = self._create_order(payload)
        plan_url = f"/api/v1/insurance-plans/{self.plan_id}"
        self.assertEqual(order["status"], "pending_payment")
        blocked = self.client.delete(plan_url)
        self.assertEqual(blocked.status_code, 409)
        self.assertEqual(blocked.json()["code"], "INSURANCE_PLAN_NOT_DELETABLE")
        items = self._assert_plan("applying", "applying")
        self.assertEqual(items[0].get("pending_order_id"), order["id"])
        for plans in (self.client.get("/api/v1/insurance-plans").json(),
                      self.client.get("/api/v1/insurance-plans/page").json()["items"]):
            self.assertEqual(plans[0]["items"][0]["pending_order_id"], order["id"])
        self.assertEqual(self.client.get("/api/v1/policies").json(), [])

        pay_url = f"/api/v1/orders/{order['id']}/pay"
        paid = self.client.post(pay_url)
        self.assertEqual(paid.status_code, 200, paid.text)
        self.assertEqual(paid.json()["order"]["status"], "completed")
        self.assertEqual(paid.json()["policy"]["status"], "active")
        items = self._assert_plan("insured", "insured")
        self.assertIsNone(items[0].get("pending_order_id"))
        self.assertEqual(self.client.delete(plan_url).status_code, 409)
        self.assertEqual(self.client.post(pay_url).json()["policy"]["id"], paid.json()["policy"]["id"])
        self.assertEqual(self._create_order(payload)["id"], order["id"])
        self.assertEqual(self.client.post("/api/v1/orders", json=self._plan_payload()).status_code, 409)
        self.assertEqual(len(self.client.get("/api/v1/orders").json()), 1)
        self.assertEqual(len(self.client.get("/api/v1/policies").json()), 1)

    def test_pending_checkout_replay_conflicts_and_cancel_only_releases_its_own_item(self):
        payload = self._plan_payload(client_request_id="plan-checkout")
        order = self._create_order(payload)
        self.assertEqual(self._create_order(payload)["id"], order["id"])
        for duplicate in (dict(payload, client_request_id="another-key"), self._plan_payload()):
            response = self.client.post("/api/v1/orders", json=duplicate)
            self.assertEqual(response.status_code, 409, response.text)
            self.assertEqual(response.json()["code"], "ORDER_CONFLICT")
        self.assertEqual(len(self.client.get("/api/v1/orders").json()), 1)
        url = f"/api/v1/orders/{order['id']}"
        self.current_user = self.other_user
        self.assertEqual(self.client.post(url + "/cancel").status_code, 404)
        self.current_user = self.owner
        self._assert_plan("applying", "applying")
        self.assertEqual(self.client.post(url + "/cancel").json()["status"], "cancelled")
        self._assert_plan("uninsured", "uninsured")
        retry = self._create_order(payload)
        self.assertNotEqual(retry["id"], order["id"])
        self.assertEqual(self.client.post(url + "/cancel").status_code, 200)
        self.assertEqual(self.client.post(url + "/pay").status_code, 409)
        self._assert_plan("applying", "applying")
        self.assertEqual(self.client.post(f"/api/v1/orders/{retry['id']}/cancel").status_code, 200)
        self.assertEqual(self.client.delete(f"/api/v1/insurance-plans/{self.plan_id}").status_code, 204)
        self.assertEqual(self.client.get(url).json()["status"], "cancelled")
        self.assertEqual(self.client.get("/api/v1/policies").json(), [])

    def test_mixed_item_states_keep_plan_protected_until_all_are_insured(self):
        second_id = uuid4()
        self.db_session.execute(text("""
            INSERT INTO insurance_plan_items (id, plan_id, product_id, priority, status)
            VALUES (:id, :plan_id, 16, 2, 'uninsured')
        """), {"id": second_id.hex, "plan_id": self.plan_id.hex})
        self.db_session.commit()
        first = self._create_order(self._plan_payload())
        self._assert_plan("applying", "applying", "uninsured")
        payload = self._plan_payload(16, second_id)
        second = self._create_order(payload)
        both = self._assert_plan("applying", "applying", "applying")
        self.assertEqual([i.get("pending_order_id") for i in both], [first["id"], second["id"]])
        self.assertEqual(self.client.post(f"/api/v1/orders/{second['id']}/cancel").status_code, 200)
        self._assert_plan("applying", "applying", "uninsured")
        self.assertEqual(self.client.post(f"/api/v1/orders/{first['id']}/pay").status_code, 200)
        self._assert_plan("applying", "insured", "uninsured")
        second = self._create_order(payload)
        self.assertEqual(self.client.post(f"/api/v1/orders/{second['id']}/cancel").status_code, 200)
        self._assert_plan("applying", "insured", "uninsured")
        self.assertEqual(self.client.delete(f"/api/v1/insurance-plans/{self.plan_id}").status_code, 409)
        second = self._create_order(payload)
        self.assertEqual(self.client.post(f"/api/v1/orders/{second['id']}/pay").status_code, 200)
        self._assert_plan("insured", "insured", "insured")
        self.assertEqual(len(self.client.get("/api/v1/policies").json()), 2)

    def test_bulk_delete_skips_pending_plan_even_if_legacy_status_was_uninsured(self):
        order = self._create_order(self._plan_payload())
        other_id = uuid4()
        self.db_session.execute(text("UPDATE insurance_plan_items SET status='uninsured'"))
        self.db_session.execute(text("UPDATE insurance_plans SET status='uninsured'"))
        self.db_session.execute(text("""
            INSERT INTO insurance_plans (id, user_id, plan_name, status)
            VALUES (:id, :owner, '可删除方案', 'uninsured')
        """), {"id": other_id.hex, "owner": self.owner})
        self.db_session.commit()
        deleted = asyncio.run(InsurancePlanService(self.facade).delete_plan(
            self.owner, InsurancePlanDelete(all_plans=True)
        ))
        self.assertEqual(deleted.affected_plan_ids, [other_id])
        self.assertEqual(deleted.protected_plan_ids, [self.plan_id])
        self.assertEqual(self.client.post("/api/v1/orders", json=self._plan_payload()).status_code, 409)
        self.assertEqual(self.client.post(f"/api/v1/orders/{order['id']}/cancel").status_code, 200)
        self.assertEqual(self.client.delete(f"/api/v1/insurance-plans/{self.plan_id}").status_code, 204)

    def test_legacy_duplicate_pending_orders_require_cancelling_the_extra_order_first(self):
        original = self._create_order(self._plan_payload())
        duplicate_id = uuid4()
        self.db_session.execute(text("""
            INSERT INTO orders (id, user_id, order_number, items, quote_ids, total_premium,
                                recommendation_snapshot, status)
            SELECT :id, user_id, 'ORD-LEGACY-2', items, quote_ids, total_premium,
                   recommendation_snapshot, status FROM orders
        """), {"id": duplicate_id.hex})
        self.db_session.commit()
        pay_url = f"/api/v1/orders/{original['id']}/pay"
        self.assertIsNone(self._assert_plan("applying", "applying")[0].get("pending_order_id"))
        self.assertEqual(self.client.post(pay_url).status_code, 409)
        self.assertEqual(self.client.post(f"/api/v1/orders/{duplicate_id}/cancel").status_code, 200)
        items = self._assert_plan("applying", "applying")
        self.assertEqual(items[0].get("pending_order_id"), original["id"])
        self.assertEqual(self.client.post(pay_url).status_code, 200)
        self._assert_plan("insured", "insured")

    def test_cancelling_orphaned_legacy_order_preserves_history(self):
        order = self._create_order(self._plan_payload())
        self.db_session.execute(text("DELETE FROM insurance_plans"))
        self.db_session.commit()
        url = f"/api/v1/orders/{order['id']}"
        self.assertEqual(self.client.post(url + "/pay").status_code, 422)
        self.assertEqual(self.client.post(url + "/cancel").json()["status"], "cancelled")
        self.assertEqual(self.client.get(url).json()["items"][0]["plan_id"], str(self.plan_id))
        self.assertEqual(self.client.get("/api/v1/policies").json(), [])

    def test_damaged_item_cannot_hide_snapshot_from_deletion_or_duplicate_checks(self):
        order = self._create_order(self._plan_payload())
        refs = {"plan_id": str(self.plan_id), "plan_item_id": str(self.item_id)}
        self._replace_order_refs(order, {"plan_id": "bad", "plan_item_id": [1]}, refs, legacy=True)
        plan_url = f"/api/v1/insurance-plans/{self.plan_id}"
        self.assertEqual(self.client.delete(plan_url).status_code, 409)
        result = asyncio.run(InsurancePlanService(self.facade).delete_plan(
            self.owner, InsurancePlanDelete(all_plans=True)
        ))
        self.assertEqual(result.protected_plan_ids, [self.plan_id])
        self.assertEqual(self.client.post("/api/v1/orders", json=self._plan_payload()).status_code, 409)
        items = self._assert_plan("applying", "applying")
        self.assertIsNone(items[0]["pending_order_id"])
        self._assert_rejected_payment(order)
        self.assertEqual(self.client.post(f"/api/v1/orders/{order['id']}/cancel").status_code, 200)
        self.assertEqual(self.client.delete(plan_url).status_code, 204)

    def test_invalid_ids_block_payment_but_cancel_can_recover_a_unique_owned_item(self):
        refs = {"plan_id": str(self.plan_id), "plan_item_id": str(self.item_id)}
        for item, snapshot in (
            (refs, {**refs, "plan_id": "bad"}),
            ({**refs, "plan_id": "bad"}, {**refs, "plan_id": "bad"}),
            ({**refs, "plan_item_id": ""}, {**refs, "plan_item_id": {"bad": True}}),
            ({"plan_id": str(self.plan_id)}, {}),
            ({}, {"plan_item_id": str(self.item_id)}),
        ):
            with self.subTest(item=item, snapshot=snapshot):
                order = self._create_order(self._plan_payload())
                self._replace_order_refs(order, item, snapshot)
                self._assert_rejected_payment(order)
                self.assertIsNone(self._assert_plan("applying", "applying")[0]["pending_order_id"])
                url = f"/api/v1/orders/{order['id']}/cancel"
                self.assertEqual(self.client.post(url).json()["status"], "cancelled")
                self._assert_plan("uninsured", "uninsured")

    def test_unparseable_ids_must_not_turn_a_linked_order_into_standalone_payment(self):
        order = self._create_order(self._plan_payload())
        for invalid in ("", None, False, "not-a-uuid"):
            with self.subTest(invalid=invalid):
                self._replace_order_refs(order, {"plan_id": invalid, "plan_item_id": invalid}, {})
                self._assert_rejected_payment(order)
        self.assertEqual(self.client.post(f"/api/v1/orders/{order['id']}/cancel").status_code, 200)
        # 没有能确认归属的编号，不按产品猜测要释放的方案。
        self._assert_plan("applying", "applying")

    def test_unresolvable_legacy_link_still_protects_plan_deletion_and_new_checkout(self):
        order = self._create_order(self._plan_payload())
        self._replace_order_refs(
            order,
            {"plan_id": "bad-plan", "plan_item_id": "bad-item"},
            {},
            legacy=True,
        )
        result = asyncio.run(InsurancePlanService(self.facade).delete_plan(
            self.owner, InsurancePlanDelete(all_plans=True)
        ))
        self.assertEqual(result.protected_plan_ids, [self.plan_id])
        self.assertEqual(self.client.post("/api/v1/orders", json=self._plan_payload()).status_code, 409)
        self.assertEqual(self.client.post(f"/api/v1/orders/{order['id']}/cancel").status_code, 200)
        self.assertEqual(self.client.delete(f"/api/v1/insurance-plans/{self.plan_id}").status_code, 204)

    def test_inconsistent_order_snapshots_are_not_offered_for_resume_or_issued(self):
        order = self._create_order(self._plan_payload())
        for change in (
            "items=json_insert(items, '$[1]', json_object('product_id', 16))",
            "recommendation_snapshot='[false]'",
            "items=json_remove(items,'$[0].plan_id','$[0].plan_item_id'), "
            "recommendation_snapshot=json_remove(recommendation_snapshot,'$.plan_id','$.plan_item_id')",
        ):
            with self.subTest(change=change):
                self.db_session.execute(text("UPDATE orders SET items=:items, recommendation_snapshot=:snapshot"),
                                        {"items": json.dumps(order["items"]),
                                         "snapshot": json.dumps(order["recommendation_snapshot"])})
                self.db_session.execute(text(f"UPDATE orders SET {change}"))
                self.db_session.commit()
                self.assertIsNone(self._assert_plan("applying", "applying")[0]["pending_order_id"])
                self._assert_rejected_payment(order)

    def test_damaged_snapshot_containers_remain_readable_and_cancellable(self):
        for change in ("items='[null]'", "items='{}'", "recommendation_snapshot='[true]'"):
            with self.subTest(change=change):
                order = self._create_order(self._checkout_payload(self._create_quote(13)["id"]))
                self.db_session.execute(text(f"UPDATE orders SET {change} WHERE id=:id"),
                                        {"id": UUID(order["id"]).hex})
                self.db_session.commit()
                self.assertEqual(self.client.get("/api/v1/orders/page").status_code, 200)
                self._assert_rejected_payment(order)
                self.assertEqual(self.client.post(f"/api/v1/orders/{order['id']}/cancel").status_code, 200)

    def test_item_only_reference_preserves_legacy_plan_while_unrelated_plan_can_be_deleted(self):
        order = self._create_order(self._plan_payload())
        self._replace_order_refs(order, {"plan_item_id": self.item_id.hex.upper()}, {}, legacy=True)
        other_id = uuid4()
        self.db_session.execute(text("""
            INSERT INTO insurance_plans (id,user_id,plan_name,status) VALUES (:id,:user,'无关方案','uninsured')
        """), {"id": other_id.hex, "user": self.owner})
        self.db_session.commit()
        result = asyncio.run(InsurancePlanService(self.facade).delete_plan(
            self.owner, InsurancePlanDelete(all_plans=True)
        ))
        self.assertEqual(result.protected_plan_ids, [self.plan_id])
        self.assertEqual(result.affected_plan_ids, [other_id])
        self.assertEqual(self.client.post(f"/api/v1/orders/{order['id']}/cancel").status_code, 200)
        self._assert_plan("uninsured", "uninsured")

    def test_unrelated_product_cannot_release_a_reserved_item_on_cancel(self):
        order = self._create_order(self._plan_payload())
        self.db_session.execute(text("UPDATE orders SET items=json_set(items, '$[0].product_id', 16)"))
        self.db_session.commit()
        self._assert_rejected_payment(order)
        self.assertEqual(self.client.post(f"/api/v1/orders/{order['id']}/cancel").status_code, 200)
        self._assert_plan("applying", "applying")

    def test_conflicting_references_protect_both_plans_without_resuming_or_releasing_either(self):
        order = self._create_order(self._plan_payload())
        other_plan, other_item = uuid4(), uuid4()
        self.db_session.execute(text("""
            INSERT INTO insurance_plans (id,user_id,plan_name,status) VALUES (:id,:user,'另一方案','uninsured')
        """), {"id": other_plan.hex, "user": self.owner})
        self.db_session.execute(text("""
            INSERT INTO insurance_plan_items (id,plan_id,product_id,priority,status)
            VALUES (:id,:plan,13,1,'uninsured')
        """), {"id": other_item.hex, "plan": other_plan.hex})
        self._replace_order_refs(order,
            {"plan_id": str(self.plan_id), "plan_item_id": str(self.item_id)},
            {"plan_id": str(other_plan), "plan_item_id": str(other_item)},
        )
        result = asyncio.run(InsurancePlanService(self.facade).delete_plan(
            self.owner, InsurancePlanDelete(all_plans=True)
        ))
        self.assertEqual(set(result.protected_plan_ids), {self.plan_id, other_plan})
        plans = self.client.get("/api/v1/insurance-plans/page").json()["items"]
        self.assertTrue(all(p["items"][0]["pending_order_id"] is None for p in plans))
        self._assert_rejected_payment(order)
        self.assertEqual(self.client.post(f"/api/v1/orders/{order['id']}/cancel").status_code, 200)
        self._assert_plan("applying", "applying")
        self.assertEqual(self.client.delete(f"/api/v1/insurance-plans/{other_plan}").status_code, 204)

    def test_snapshot_only_order_is_still_payable_and_invalid_duplicate_keeps_item_reserved(self):
        order = self._create_order(self._plan_payload())
        refs = {"plan_id": str(self.plan_id), "plan_item_id": str(self.item_id)}
        self._replace_order_refs(order, {}, refs)
        self.assertEqual(self._assert_plan("applying", "applying")[0]["pending_order_id"], order["id"])
        other = self._create_order(self._checkout_payload(self._create_quote(13)["id"]))
        self._replace_order_refs(other, {"plan_item_id": "bad"}, refs)
        url = f"/api/v1/orders/{order['id']}"
        self.assertEqual(self.client.post(url + "/pay").status_code, 409)
        self.assertIsNone(self._assert_plan("applying", "applying")[0]["pending_order_id"])
        self.assertEqual(self.client.post(f"/api/v1/orders/{other['id']}/cancel").status_code, 200)
        self._assert_plan("applying", "applying")
        self.assertEqual(self.client.post(url + "/pay").status_code, 200)
        self._assert_plan("insured", "insured")

    def test_invalid_plan_links_or_rejected_underwriting_do_not_reserve_items(self):
        for payload in (self._plan_payload(16), self._plan_payload(item_id=uuid4()),
                        self._plan_payload(disclosures_accepted=False)):
            self.assertEqual(self.client.post("/api/v1/orders", json=payload).status_code, 422)
        self.current_user = self.other_user
        self.assertEqual(self.client.post("/api/v1/orders", json=self._plan_payload()).status_code, 422)
        self.current_user = self.owner
        self._assert_plan("uninsured", "uninsured")
        self.assertEqual(self.client.get("/api/v1/orders").json(), [])

    def test_failed_transactions_roll_back_order_plan_item_and_policy_together(self):
        payload = self._plan_payload()
        with patch.object(self.facade, "commit", side_effect=RuntimeError("commit failed")):
            with self.assertRaisesRegex(RuntimeError, "commit failed"):
                self.client.post("/api/v1/orders", json=payload)
        self._assert_plan("uninsured", "uninsured")
        self.assertEqual(self.client.get("/api/v1/orders").json(), [])
        order = self._create_order(payload)
        url = f"/api/v1/orders/{order['id']}"
        for action in ("cancel", "pay"):
            with patch.object(self.facade, "commit", side_effect=RuntimeError("commit failed")):
                with self.assertRaisesRegex(RuntimeError, "commit failed"):
                    self.client.post(f"{url}/{action}")
            self._assert_plan("applying", "applying")
            self.assertEqual(self.client.get(url).json()["status"], "pending_payment")
            self.assertEqual(self.client.get("/api/v1/policies").json(), [])
        self.assertEqual(self.client.post(url + "/pay").status_code, 200)
        self._assert_plan("insured", "insured")

    def test_cancel_releases_even_a_request_id_containing_the_old_cancelled_marker(self):
        payload = self._plan_payload(client_request_id="abc:cancelled:still-valid")
        original = self._create_order(payload)
        self.assertEqual(self.client.post(f"/api/v1/orders/{original['id']}/cancel").status_code, 200)
        retry = self._create_order(payload)
        self.assertNotEqual(retry["id"], original["id"])
        self.assertEqual(self._create_order(payload)["id"], retry["id"])

    def test_recheckout_reclaims_key_retained_by_legacy_cancellation(self):
        payload = self._plan_payload(client_request_id="abc:cancelled:still-valid")
        original = self._create_order(payload)
        # 旧版遇到请求编号里已有 :cancelled: 时，取消只改订单状态，原键仍然唯一占用。
        self.db_session.execute(text("UPDATE orders SET status='cancelled'"))
        self.db_session.execute(text("UPDATE insurance_plans SET status='uninsured'"))
        self.db_session.execute(text("UPDATE insurance_plan_items SET status='uninsured'"))
        self.db_session.commit()
        retry = self._create_order(payload)
        self.assertNotEqual(retry["id"], original["id"])
        self.assertEqual(self._create_order(payload)["id"], retry["id"])
        self.assertEqual(self.db_session.execute(text(
            "SELECT status, idempotency_key FROM orders ORDER BY status"
        )).all(), [("cancelled", None), ("pending_payment", "checkout:11:abc:cancelled:still-valid")])

    def test_task_cancellation_after_flush_rolls_back_without_waiting_for_session_close(self):
        order = self._create_order(self._plan_payload())

        async def interrupt_payment():
            async def cancel_before_commit():
                await self.facade.flush()
                asyncio.current_task().cancel()
                await asyncio.sleep(0)

            with patch.object(self.facade, "commit", cancel_before_commit):
                task = asyncio.create_task(OrderService(self.facade).pay_order(self.owner, UUID(order["id"])))
                with self.assertRaises(asyncio.CancelledError):
                    await task

        asyncio.run(interrupt_payment())
        self.assertFalse(self.db_session.in_transaction())
        self._assert_plan("applying", "applying")
        self.assertEqual(self.client.get(f"/api/v1/orders/{order['id']}").json()["status"], "pending_payment")
        self.assertEqual(self.client.get("/api/v1/policies").json(), [])

    def test_incomplete_application_never_issues_and_cancellation_releases_plan(self):
        for mutation in (
            'recommendation_snapshot=NULL',
            "recommendation_snapshot=json_remove(recommendation_snapshot, '$.holder')",
            "recommendation_snapshot=json_set(recommendation_snapshot, '$.insured.name', '  ')",
            "recommendation_snapshot=json_set(recommendation_snapshot, '$.insured', 'invalid')",
            "recommendation_snapshot=json_remove(recommendation_snapshot, '$.insured.id_no_masked')",
            "recommendation_snapshot=json_set(recommendation_snapshot, '$.insured.id_age', 31)",
            "recommendation_snapshot=json_remove(recommendation_snapshot, '$.beneficiary')",
            "recommendation_snapshot=json_set(recommendation_snapshot, '$.beneficiary.type', 'designated')",
            "recommendation_snapshot=json_remove(recommendation_snapshot, '$.disclosures_accepted')",
            "recommendation_snapshot=json_remove(recommendation_snapshot, '$.quote_answers')",
            "recommendation_snapshot=json_set(recommendation_snapshot, '$.quote_answers.\"insured.age\"', 32)",
            "items=json_set(items, '$[0].coverage_amount', 1000000)",
            "items=json_set(items, '$[0].coverage_period', '1y')",
            "items=json_set(items, '$[0].premium_amount', 0)",
        ):
            with self.subTest(mutation=mutation):
                order = self._create_order(self._plan_payload())
                self.db_session.execute(text(f"UPDATE orders SET {mutation} WHERE status='pending_payment'"))
                self.db_session.commit()
                self._assert_rejected_payment(order)
                self._assert_plan('applying', 'applying')
                self.assertEqual(self.client.post(f"/api/v1/orders/{order['id']}/cancel").status_code, 200)
                self._assert_plan('uninsured', 'uninsured')

    def test_legacy_pending_order_without_matching_quote_cannot_issue_but_can_cancel(self):
        for change in (
            "UPDATE orders SET quote_ids='[]' WHERE status='pending_payment'",
            "DELETE FROM premium_quotes",
            "UPDATE premium_quotes SET user_id=22",
            "UPDATE premium_quotes SET product_id=16",
            "UPDATE premium_quotes SET total_premium=1",
            "UPDATE premium_quotes SET answers=json_set(answers, '$.\"coverage.coverage_amount\"', 750000)",
            "UPDATE premium_quotes SET answers=json_remove(answers, '$.\"coverage.coverage_period\"')",
            "UPDATE premium_quotes SET answers='[]'",
        ):
            with self.subTest(change=change):
                order = self._create_order(self._plan_payload())
                self.db_session.execute(text(change))
                self.db_session.commit()
                url = f"/api/v1/orders/{order['id']}"
                denied = self.client.post(url + "/pay")
                self.assertEqual(denied.status_code, 422)
                self.assertEqual(denied.json()["code"], "INVALID_ORDER_QUOTE")
                self.assertEqual(self.client.get("/api/v1/policies").json(), [])
                self._assert_plan("applying", "applying")
                self.assertEqual(self.client.post(url + "/cancel").status_code, 200)
                self._assert_plan("uninsured", "uninsured")

    def test_unexpired_old_annual_quote_can_be_used_for_a_new_order_and_paid(self):
        quote = self._create_quote()
        self.db_session.execute(text("""
            UPDATE premium_quotes SET schema_version='category_default.v1',
              answers=json_remove(answers, '$."coverage.coverage_period"'),
              request_params=json_remove(request_params, '$.answers."coverage.coverage_period"')
        """))
        self.db_session.commit()
        order = self._create_order(self._checkout_payload(quote['id']))
        self.assertEqual(order['items'][0]['coverage_period'], '1y')
        paid = self.client.post(f"/api/v1/orders/{order['id']}/pay")
        self.assertEqual(paid.status_code, 200, paid.text)
        self.assertEqual(paid.json()['policy']['coverage_snapshot']['coverage_period'], '1y')

    def test_unknown_template_cannot_fill_missing_period_on_payment(self):
        order = self._create_order(self._checkout_payload(self._create_quote()['id']))
        self.db_session.execute(text("""
            UPDATE premium_quotes SET schema_version='unknown',
              answers=json_remove(answers, '$."coverage.coverage_period"'),
              request_params=json_remove(request_params, '$.answers."coverage.coverage_period"')
        """))
        self.db_session.execute(text("""
            UPDATE orders SET items=json_set(items, '$[0].coverage_period', NULL),
              recommendation_snapshot=json_remove(recommendation_snapshot, '$.quote_answers."coverage.coverage_period"')
        """))
        self.db_session.commit()
        self._assert_rejected_payment(order)

    def test_old_annual_order_with_complete_application_can_still_pay_after_quote_expiry(self):
        order = self._create_order(self._checkout_payload(self._create_quote()['id']))
        self.db_session.execute(text("""
            UPDATE premium_quotes SET schema_version='category_default.v1', expires_at='2020-01-01 00:00:00',
              answers=json_remove(answers, '$."coverage.coverage_period"'),
              request_params=json_remove(request_params, '$.answers."coverage.coverage_period"')
        """))
        self.db_session.execute(text("""
            UPDATE orders SET items=json_set(items, '$[0].coverage_period', NULL),
              recommendation_snapshot=json_remove(recommendation_snapshot, '$.quote_answers."coverage.coverage_period"')
        """))
        self.db_session.commit()
        paid = self.client.post(f"/api/v1/orders/{order['id']}/pay")
        self.assertEqual(paid.status_code, 200, paid.text)
        self.assertEqual(paid.json()['policy']['coverage_snapshot']['coverage_period'], '1y')

    def test_missing_or_unknown_life_period_does_not_create_an_order(self):
        schema = self.client.get('/api/v1/products/19/pricing-schema').json()
        for period in (None, 'bad', '1y'):
            with self.subTest(period=period):
                quote = self.client.post('/api/v1/quotes', json={'product_id': 19, 'answers': schema['default_answers']}).json()
                answers = dict(quote['answers'])
                if period is None:
                    answers.pop('coverage.coverage_period', None)
                else:
                    answers['coverage.coverage_period'] = period
                self.db_session.execute(text('UPDATE premium_quotes SET answers=:a, request_params=:p WHERE id=:id'), {
                    'a': json.dumps(answers), 'p': json.dumps({'answers': answers}), 'id': UUID(quote['id']).hex,
                })
                self.db_session.commit()
                result = self.client.post('/api/v1/orders', json=self._checkout_payload(quote['id']))
                self.assertEqual(result.status_code, 422, result.text)
        self.assertEqual(self.client.get('/api/v1/orders').json(), [])

    def test_same_quote_cannot_issue_twice_with_different_request_ids(self):
        quote = self._create_quote()
        first = self._checkout_payload(quote["id"], client_request_id="web-original")
        order = self._create_order(first)
        for paid in (False, True):
            if paid:
                url = f"/api/v1/orders/{order['id']}/pay"
                policy = self.client.post(url).json()["policy"]
                self.assertEqual(self.client.post(url).json()["policy"]["id"], policy["id"])
            self.assertEqual(self._create_order(first)["id"], order["id"])
            for key in ("mobile-retry", None):
                response = self.client.post("/api/v1/orders", json={**first, "client_request_id": key})
                self.assertEqual(response.status_code, 409, response.text)
                self.assertEqual(response.json()["code"], "ORDER_CONFLICT")
        self.assertEqual(len(self.client.get("/api/v1/orders").json()), 1)
        self.assertEqual(len(self.client.get("/api/v1/policies").json()), 1)

    def test_quote_index_conflict_returns_409_without_hiding_unrelated_database_errors(self):
        from types import SimpleNamespace
        from sqlalchemy.exc import IntegrityError
        from app.modules.order.exceptions import OrderConflictError

        data = OrderCreate.model_validate(self._plan_payload())
        service = OrderService(self.facade)
        for index_name, expected in (("uk_orders_active_quote", OrderConflictError),
                                     ("orders_order_number_key", IntegrityError)):
            error = Exception("duplicate key")
            error.diag = SimpleNamespace(constraint_name=index_name)
            with self.subTest(index_name=index_name), patch.object(
                service.repository, "insert_order_if_absent", side_effect=IntegrityError(None, None, error),
            ):
                with self.assertRaises(expected):
                    asyncio.run(service.create_order(self.owner, data))
                self.assertFalse(self.db_session.in_transaction())
        self._assert_plan("uninsured", "uninsured")

    def test_quote_reservation_is_shared_by_direct_and_plan_checkout_until_cancelled(self):
        plan = self._plan_payload(client_request_id="plan-first")
        direct = self._checkout_payload(plan["quote_id"])
        original = self._create_order(direct)
        self.assertEqual(self.client.post("/api/v1/orders", json=plan).status_code, 409)
        self._assert_plan("uninsured", "uninsured")
        self.assertEqual(self.client.post(f"/api/v1/orders/{original['id']}/cancel").status_code, 200)
        linked = self._create_order(plan)
        self.assertNotEqual(linked["id"], original["id"])
        self.assertEqual(self.client.post("/api/v1/orders", json=direct).status_code, 409)
        self._assert_plan("applying", "applying")

    def test_legacy_duplicate_direct_orders_must_be_resolved_before_payment(self):
        data = self._checkout_payload(self._create_quote()["id"], client_request_id="first-order")
        order = self._create_order(data)
        pay_url = f"/api/v1/orders/{order['id']}/pay"
        def legacy_copy():
            duplicate = uuid4()
            self.db_session.execute(text("""
                INSERT INTO orders (id, user_id, order_number, items, quote_ids, total_premium,
                                    recommendation_snapshot, status)
                SELECT :new, user_id, :number, items, quote_ids, total_premium,
                       recommendation_snapshot, 'pending_payment' FROM orders WHERE id=:original
            """), {"new": duplicate.hex, "number": str(duplicate), "original": UUID(order["id"]).hex})
            self.db_session.commit()
            return f"/api/v1/orders/{duplicate}"

        duplicate = legacy_copy()
        self.assertEqual(self.client.post(pay_url).status_code, 409)
        self.assertEqual(self.client.post(duplicate + "/pay").status_code, 409)
        self.assertEqual(self.client.post(duplicate + "/cancel").status_code, 200)
        paid = self.client.post(pay_url).json()["policy"]
        leftover = legacy_copy()
        self.assertEqual(self.client.post(leftover + "/pay").status_code, 409)
        self.assertEqual(self.client.post(pay_url).json()["policy"]["id"], paid["id"])
        self.assertEqual(self.client.post(leftover + "/cancel").status_code, 200)
        self.assertEqual(len(self.client.get("/api/v1/policies").json()), 1)

    def test_policy_profile_uses_issued_answers_and_preserves_plan_separately(self):
        original = {"age": 30, "gender": "male", "年龄": "30岁", "social_security": "yes"}
        self.db_session.execute(text("UPDATE insurance_plans SET insured_profile=:profile"),
                                {"profile": json.dumps(original)})
        self.db_session.commit()
        quote = self._create_quote(13, age=40)
        order = self._create_order(self._checkout_payload(
            quote["id"], 40, plan_id=str(self.plan_id), plan_item_id=str(self.item_id)))
        url = f"/api/v1/orders/{order['id']}/pay"
        policy = self.client.post(url).json()["policy"]
        expected = {"age": 40, "gender": "female"}
        snapshot = policy["policy_snapshot"]
        self.assertEqual(snapshot["insured_profile"], expected)
        self.assertEqual(snapshot["recommendation_profile"], original)
        self.assertEqual(self.client.get(f"/api/v1/insurance-plans/{self.plan_id}").json()["insured_profile"], original)
        # 历史快照只有原画像和报价，读取时同样以实际报价为准，数据库原值不变。
        legacy = {**snapshot, "insured_profile": original}
        legacy.pop("recommendation_profile")
        self.db_session.execute(text("UPDATE policies SET policy_snapshot=:legacy"), {"legacy": json.dumps(legacy)})
        self.db_session.commit()
        self.db_session.expire_all()
        for result in (self.client.get("/api/v1/policies").json()[0],
                       self.client.get("/api/v1/policies/page").json()["items"][0],
                       self.client.get(f"/api/v1/policies/{policy['id']}").json(),
                       self.client.post(url).json()["policy"]):
            self.assertEqual(result["policy_snapshot"]["insured_profile"], expected)
            self.assertEqual(result["policy_snapshot"]["recommendation_profile"], original)
        self.assertEqual(json.loads(self.db_session.scalar(text("SELECT policy_snapshot FROM policies"))), legacy)

    def test_direct_policy_includes_actual_social_security_even_without_a_plan(self):
        quote = self._create_quote(16, age=40, extra_answers={"insured.social_security": "no"})
        order = self._create_order(self._checkout_payload(quote["id"], age=40))
        paid = self.client.post(f"/api/v1/orders/{order['id']}/pay").json()["policy"]
        self.assertEqual(paid["policy_snapshot"].get("insured_profile"), {"age": 40, "social_security": "no"})
        self.assertNotIn("recommendation_profile", paid["policy_snapshot"])

    def test_replaying_a_plan_checkout_after_expiry_returns_only_the_accepted_order(self):
        payload = self._plan_payload(client_request_id="accepted-plan-order")
        order = self._create_order(payload)
        self.db_session.execute(text("UPDATE premium_quotes SET expires_at='2020-01-01 00:00:00'"))
        self.db_session.commit()
        self.assertEqual(self._create_order(payload)["id"], order["id"])
        conflict = {**payload, "holder": {**payload["holder"], "name": "陈小安"}}
        self.assertEqual(self.client.post("/api/v1/orders", json=conflict).status_code, 409)
        self.assertEqual(self.client.post(f"/api/v1/orders/{order['id']}/cancel").status_code, 200)
        self.assertEqual(self.client.post("/api/v1/orders", json=payload).status_code, 422)
        self._assert_plan("uninsured", "uninsured")

    def test_replay_compares_complete_identity_and_disclosures_without_storing_them(self):
        payload = self._plan_payload(client_request_id="compare-whole-application")
        order = self._create_order(payload)
        original_id = payload["insured"]["id_no"]
        # 只改变脱敏后不可见的部分，证件前六位和后四位相同。
        changed_id = original_id[:6] + "19700101" + original_id[-4:]
        for field, change in (
            ("insured", {"id_no": changed_id}),
            ("holder", {"id_no": changed_id}),
            ("health_disclosure", {"abnormal_items": ["补充告知"]}),
            ("health_disclosure", {"note": "新填的告知内容"}),
        ):
            with self.subTest(field=field, keys=list(change)):
                modified = {**payload, field: {**payload[field], **change}}
                response = self.client.post("/api/v1/orders", json=modified)
                self.assertEqual(response.status_code, 409)
        self.assertEqual(self._create_order(payload)["id"], order["id"])
        self.assertNotIn(original_id, str(self.db_session.execute(text("SELECT * FROM orders")).all()))
        self.assertEqual(len(self.client.get("/api/v1/orders").json()), 1)

    def test_same_request_arriving_during_checkout_returns_one_order(self):
        data = OrderCreate.model_validate(self._checkout_payload(
            self._create_quote()["id"], client_request_id="two-simultaneous-submits"
        ))
        service = OrderService(self.facade)
        lookup = service.repository.find_by_idempotency_key
        committed = []

        async def interleaved_lookup(key):
            previous = await lookup(key)
            if not committed:
                with Session(self.engine, expire_on_commit=False) as other:
                    committed.append(await OrderService(AsyncSessionFacade(other)).create_order(self.owner, data))
            return previous

        with patch.object(service.repository, "find_by_idempotency_key", interleaved_lookup):
            replay = asyncio.run(service.create_order(self.owner, data))
        self.assertEqual(replay.id, committed[0].id)
        self.assertEqual(len(self.client.get("/api/v1/orders").json()), 1)

    def test_quote_expiry_after_checkout_does_not_invalidate_an_accepted_order(self):
        order = self._create_order(self._plan_payload())
        self.db_session.execute(text("UPDATE premium_quotes SET expires_at='2020-01-01 00:00:00'"))
        self.db_session.commit()
        paid = self.client.post(f"/api/v1/orders/{order['id']}/pay")
        self.assertEqual(paid.status_code, 200, paid.text)
        self.assertEqual(paid.json()["order"]["status"], "completed")

    def test_underwriting_rejects_health_abnormal_age_mismatch_and_expired_quote(self):
        quote = self._create_quote(product_id=16, age=30)

        # 1. 未勾选客户告知
        no_disc = self._checkout_payload(quote["id"], age=30, disclosures_accepted=False)
        res_disc = self.client.post("/api/v1/orders", json=no_disc)
        self.assertEqual(res_disc.status_code, 422)
        self.assertEqual(res_disc.json()["code"], "UNDERWRITING_REJECTED")

        # 2. 健康告知异常引导人工核保复议
        abnormal = self._checkout_payload(
            quote["id"],
            age=30,
            health_disclosure={"has_abnormal": True, "abnormal_items": ["近2年住院"]},
        )
        res_abn = self.client.post("/api/v1/orders", json=abnormal)
        self.assertEqual(res_abn.status_code, 422)
        self.assertEqual(res_abn.json()["code"], "UNDERWRITING_MANUAL_REVIEW_REQUIRED")

        # 3. 身份证出生年龄与试算年龄不一致（试算 30 岁，证件填 48 岁）
        mismatch = self._checkout_payload(quote["id"], age=48)
        res_mismatch = self.client.post("/api/v1/orders", json=mismatch)
        self.assertEqual(res_mismatch.status_code, 422)
        self.assertEqual(res_mismatch.json()["code"], "UNDERWRITING_REJECTED")
        self.assertIn("不一致", res_mismatch.json()["message"])

        # 4. 试算单过期后拒绝下单
        with self.engine.begin() as conn:
            past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
            conn.execute(
                text("UPDATE premium_quotes SET expires_at = :past WHERE id = :qid"),
                {"past": past, "qid": quote["id"].replace("-", "")},
            )
        expired_res = self.client.post("/api/v1/orders", json=self._checkout_payload(quote["id"], age=30))
        self.assertEqual(expired_res.status_code, 422)
        self.assertEqual(expired_res.json()["code"], "INVALID_ORDER_QUOTE")

    def test_cancel_pending_order_allows_recheckout_and_enforces_isolation(self):
        quote = self._create_quote(product_id=16, age=30)
        order = self.client.post(
            "/api/v1/orders",
            json=self._checkout_payload(quote["id"], age=30),
        ).json()

        # 他人无法支付或取消我的订单
        self.current_user = self.other_user
        self.assertEqual(self.client.post(f"/api/v1/orders/{order['id']}/pay").status_code, 404)
        self.assertEqual(self.client.post(f"/api/v1/orders/{order['id']}/cancel").status_code, 404)

        # 本人取消待支付订单后，释放幂等键允许用同一有效 quote_id 重新下单
        self.current_user = self.owner
        cancel_res = self.client.post(f"/api/v1/orders/{order['id']}/cancel")
        self.assertEqual(cancel_res.status_code, 200)
        self.assertEqual(cancel_res.json()["status"], "cancelled")

        recreated = self.client.post(
            "/api/v1/orders",
            json=self._checkout_payload(quote["id"], age=30),
        )
        self.assertEqual(recreated.status_code, 201)
        self.assertNotEqual(recreated.json()["id"], order["id"])

    def test_pay_and_cancel_refresh_expired_updated_at_before_serialization(self):
        from app.modules.order.models import Order

        quote = self._create_quote(product_id=16, age=30)
        order_to_pay = self.client.post(
            "/api/v1/orders",
            json=self._checkout_payload(quote["id"], age=30, client_request_id="req-refresh-pay"),
        ).json()
        other_quote = self._create_quote(product_id=16, age=30)
        order_to_cancel = self.client.post(
            "/api/v1/orders",
            json=self._checkout_payload(other_quote["id"], age=30, client_request_id="req-refresh-cancel"),
        ).json()

        original_flush = self.facade.flush
        original_refresh = self.facade.refresh
        refreshed_ids = []

        async def expiring_flush():
            await original_flush()
            for oid in (order_to_pay["id"], order_to_cancel["id"]):
                obj = self.facade.session.get(Order, UUID(oid))
                if obj is not None:
                    self.facade.session.expire(obj, ["updated_at"])

        async def tracked_refresh(instance):
            refreshed_ids.append(str(instance.id))
            await original_refresh(instance)

        self.facade.flush = expiring_flush
        self.facade.refresh = tracked_refresh

        pay_res = self.client.post(f"/api/v1/orders/{order_to_pay['id']}/pay")
        self.assertEqual(pay_res.status_code, 200)
        cancel_res = self.client.post(f"/api/v1/orders/{order_to_cancel['id']}/cancel")
        self.assertEqual(cancel_res.status_code, 200)
        self.assertIn(order_to_pay["id"], refreshed_ids)
        self.assertIn(order_to_cancel["id"], refreshed_ids)

    def test_non_18_digit_id_requires_matching_birth_date(self):
        quote = self._create_quote(product_id=16, age=30)
        year = datetime.now(timezone(timedelta(hours=8))).year
        birth_year_30 = year - 30
        birth_year_50 = year - 50

        # 非 18 位证件缺失出生日期 -> 422
        missing_bd = self._checkout_payload(quote["id"], age=30)
        missing_bd["holder"]["id_no"] = "PASS123456"
        missing_bd["insured"]["id_no"] = "PASS123456"
        self.assertEqual(self.client.post("/api/v1/orders", json=missing_bd).status_code, 422)

        # 非 18 位证件填写不符试算年龄的出生日期 -> 422 UNDERWRITING_REJECTED
        mismatch_bd = self._checkout_payload(quote["id"], age=30)
        mismatch_bd["holder"]["id_no"] = "PASS123456"
        mismatch_bd["insured"]["id_no"] = "PASS123456"
        mismatch_bd["insured"]["birth_date"] = f"{birth_year_50:04d}-01-01"
        res_mismatch = self.client.post("/api/v1/orders", json=mismatch_bd)
        self.assertEqual(res_mismatch.status_code, 422)
        self.assertEqual(res_mismatch.json()["code"], "UNDERWRITING_REJECTED")

        # 18 位身份证同时传入不一致 birth_date -> 422
        conflict_bd = self._checkout_payload(quote["id"], age=30)
        conflict_bd["insured"]["birth_date"] = f"{birth_year_50:04d}-01-01"
        self.assertEqual(self.client.post("/api/v1/orders", json=conflict_bd).status_code, 422)

        # 非 18 位证件提供匹配试算年龄的出生日期 -> 201
        valid_bd = self._checkout_payload(quote["id"], age=30)
        valid_bd["holder"]["id_no"] = "PASS123456"
        valid_bd["insured"]["id_no"] = "PASS123456"
        valid_bd["insured"]["birth_date"] = f"{birth_year_30:04d}-01-01"
        res_ok = self.client.post("/api/v1/orders", json=valid_bd)
        self.assertEqual(res_ok.status_code, 201)

    def test_pay_order_enforces_strict_status_whitelist(self):
        quote = self._create_quote(product_id=16, age=30)
        order = self.client.post(
            "/api/v1/orders",
            json=self._checkout_payload(quote["id"], age=30, client_request_id="req-wl-1"),
        ).json()

        with self.engine.begin() as conn:
            conn.execute(
                text("UPDATE orders SET status = 'pending_policy' WHERE id = :oid"),
                {"oid": UUID(order["id"]).hex},
            )
        res_pending_policy = self.client.post(f"/api/v1/orders/{order['id']}/pay")
        self.assertEqual(res_pending_policy.status_code, 409)

        with self.engine.begin() as conn:
            conn.execute(
                text("UPDATE orders SET status = 'completed' WHERE id = :oid"),
                {"oid": UUID(order["id"]).hex},
            )
        # completed 但未查到保单时，拒绝重走支付流程，报 409
        res_missing_policy = self.client.post(f"/api/v1/orders/{order['id']}/pay")
        self.assertEqual(res_missing_policy.status_code, 409)


if __name__ == "__main__":
    unittest.main()
