"""Offline tests for underwriting, quote-backed order checkout, mock payment, and policy issuance."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import unittest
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
from app.modules.insurance_plan.service import InsurancePlanService
from app.modules.order.router import get_order_service, router as order_router
from app.modules.order.service import OrderService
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


def _cn_id_for_age(age: int) -> str:
    birth_year = datetime.now(timezone.utc).year - age
    return f"110101{birth_year:04d}01011234"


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
                (16, '安心百万医疗险2026', 'p16.md', 'medical', '安和财险', 210.00, '30天-70周岁', 'active')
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
        id_no = _cn_id_for_age(age)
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

    def test_plan_linked_checkout_updates_plan_without_duplicate_backfill(self):
        quote = self._create_quote(product_id=13, age=30)
        payload = self._checkout_payload(
            quote["id"],
            age=30,
            plan_id=str(self.plan_id),
            plan_item_id=str(self.item_id),
        )
        order = self.client.post("/api/v1/orders", json=payload).json()
        pay_res = self.client.post(f"/api/v1/orders/{order['id']}/pay")
        self.assertEqual(pay_res.status_code, 200)

        plan = self.client.get(f"/api/v1/insurance-plans/{self.plan_id}").json()
        self.assertEqual(plan["status"], "insured")
        self.assertEqual(plan["items"][0]["status"], "insured")

        # 读路径自愈不会对通过新流程出单的方案项重复补建第二张订单或保单
        for _ in range(2):
            orders = self.client.get("/api/v1/orders").json()
            policies = self.client.get("/api/v1/policies").json()
            self.assertEqual(len(orders), 1)
            self.assertEqual(len(policies), 1)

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
        order_to_cancel = self.client.post(
            "/api/v1/orders",
            json=self._checkout_payload(quote["id"], age=30, client_request_id="req-refresh-cancel"),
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
        birth_year_30 = datetime.now(timezone.utc).year - 30
        birth_year_50 = datetime.now(timezone.utc).year - 50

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
