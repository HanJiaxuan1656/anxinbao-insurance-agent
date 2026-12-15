"""Offline router, pricing engine, persistence and advisor tool tests."""

from contextlib import asynccontextmanager
from datetime import datetime, timezone
from decimal import Decimal
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from langchain.tools import ToolRuntime
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from app.agents.insurance_advisor import SYSTEM_PROMPT, init_insurance_advisor
from app.agents.schemas import InsuranceAgentContext
from app.agents.tools import calculate_premium_quote, get_product_pricing_schema
from app.core.exceptions import ApplicationError
from app.modules.auth.dependencies import get_current_user_id
from app.modules.pricing.router import get_pricing_service, router as pricing_router
from app.modules.pricing.schemas import PremiumQuoteRead, QuoteBreakdownItem
from app.modules.pricing.service import PricingService


class AsyncSessionFacade:
    """Run real SQLAlchemy queries against an in-memory SQLite transaction."""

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

    async def flush(self):
        self.session.flush()

    async def commit(self):
        self.session.commit()

    async def rollback(self):
        self.session.rollback()


class PricingApiTests(unittest.TestCase):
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

        with self.engine.begin() as connection:
            connection.exec_driver_sql("""
                CREATE TABLE users (
                    id BIGINT PRIMARY KEY,
                    username VARCHAR(80) NOT NULL
                )
            """)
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
                CREATE TABLE rate_table_files (
                    id CHAR(32) PRIMARY KEY,
                    product_id BIGINT NOT NULL REFERENCES products(id),
                    file_name VARCHAR(300) NOT NULL,
                    file_path VARCHAR(500) NOT NULL,
                    file_hash VARCHAR(64),
                    parser_version VARCHAR(50),
                    status VARCHAR(20) NOT NULL,
                    validation_report JSON,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
                    activated_at DATETIME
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
                    rate_file_id CHAR(32) REFERENCES rate_table_files(id),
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

            connection.exec_driver_sql(
                "INSERT INTO users (id, username) VALUES (11, 'owner'), (22, 'other')"
            )
            connection.exec_driver_sql("""
                INSERT INTO products (id, name, clause_name, category, insurer, min_premium, max_premium, target_group, status)
                VALUES
                (2, '达尔文12号重大疾病保险', 'p2.pdf', 'critical_illness', '复星联合健康保险', 561.00, 4815.00, '28天-35周岁（1-4类职业）', 'active'),
                (6, '众安尊享e生百万医疗险2026版', 'p6.pdf', 'medical', '众安保险', 255.00, 1420.00, '30天-70周岁（1-6类职业）', 'active'),
                (13, '康护一生2026重疾险', 'p13.md', 'critical_illness', '安和人寿', 620.00, 5200.00, '28天-50周岁', 'active'),
                (16, '安心百万医疗险', 'p16.md', 'medical', '安和财险', 210.00, 1680.00, '30天-70周岁', 'active'),
                (19, '安和传世2026终身寿险', 'p19.md', 'life', '安和人寿', 5000.00, NULL, '30天-60周岁', 'active'),
                (23, '银发守护老年意外险', 'p23.md', 'accident', '恒安财产保险', 128.00, 368.00, '50-80周岁', 'active'),
                (99, '已下架测试产品', 'p99.md', 'medical', '测试保司', 100.00, 500.00, '18-60周岁', 'inactive')
            """)

            self.schema_6_id = uuid4().hex
            self.schema_2_id = uuid4().hex
            self.adapter_6_id = uuid4().hex
            self.adapter_2_id = uuid4().hex
            self.binding_6_id = uuid4().hex
            self.binding_2_id = uuid4().hex

            schema_6 = json.dumps({
                "title": "众安尊享e生百万医疗险2026版试算",
                "fields": [
                    {"key": "plan_code", "label": "保障计划", "type": "plan_select", "required": True, "options_ref": "plan_options"},
                    {"key": "insured.age", "label": "被保人年龄", "type": "integer", "required": True, "min": 0, "max": 70},
                    {"key": "insured.social_security", "label": "是否有社保", "type": "select", "required": True, "options": [{"value": "yes", "label": "有"}, {"value": "no", "label": "无"}]},
                    {"key": "coverage.deductible", "label": "免赔额", "type": "money", "required": True, "options": [0, 10000]},
                    {"key": "coverage.coverage_amount", "label": "一般医疗保额", "type": "money", "required": True, "options": [1000000, 2000000]},
                ],
                "plan_options": [
                    {"value": "standard", "label": "标准版"},
                    {"value": "plus", "label": "升级版"},
                ],
                "rules": [],
            })
            schema_2 = json.dumps({
                "title": "达尔文12号重大疾病保险试算",
                "fields": [
                    {"key": "plan_code", "label": "保障计划", "type": "plan_select", "required": True, "options_ref": "plan_options"},
                    {"key": "insured.age", "label": "被保人年龄", "type": "integer", "required": True, "min": 0, "max": 35},
                    {"key": "insured.gender", "label": "被保人性别", "type": "select", "required": True, "options": [{"value": "male", "label": "男"}, {"value": "female", "label": "女"}]},
                    {"key": "coverage.coverage_amount", "label": "基本保险金额", "type": "money", "required": True, "options": [300000, 500000, 1000000]},
                    {"key": "coverage.payment_period", "label": "缴费年限", "type": "select", "required": True, "options": [{"value": "10y", "label": "10年"}, {"value": "20y", "label": "20年"}, {"value": "30y", "label": "30年"}]},
                    {"key": "coverage.coverage_period", "label": "保障期限", "type": "select", "required": True, "options": [{"value": "lifetime", "label": "终身"}]},
                ],
                "plan_options": [
                    {"value": "standard", "label": "标准责任"},
                    {"value": "classic", "label": "经典责任"},
                ],
                "rules": [],
            })
            connection.exec_driver_sql(
                """
                INSERT INTO product_pricing_schemas (id, product_id, scenario, schema_version, schema_json, status, activated_at)
                VALUES (?, 6, 'premium_by_coverage', '2026-06-09.v1', ?, 'active', ?),
                       (?, 2, 'premium_by_coverage', '2026-06-09.v1', ?, 'active', ?)
                """,
                (
                    self.schema_6_id, schema_6, datetime.now(timezone.utc).isoformat(),
                    self.schema_2_id, schema_2, datetime.now(timezone.utc).isoformat(),
                ),
            )
            connection.exec_driver_sql(
                """
                INSERT INTO insurer_api_adapters (id, insurer_code, adapter_type, adapter_name, status)
                VALUES (?, 'mock_zhongan', 'mock', '众安保险 mock 试算适配器', 'active'),
                       (?, 'mock_fosun', 'mock', '复星联合 mock 试算适配器', 'active')
                """,
                (self.adapter_6_id, self.adapter_2_id),
            )
            mock_6 = json.dumps({
                "base_premium_by_plan": {"standard": 300, "plus": 460},
                "age_factor": [{"min": 0, "max": 30, "factor": 1.0}, {"min": 31, "max": 50, "factor": 1.6}],
                "social_security_factor": {"yes": 1.0, "no": 1.3},
                "deductible_factor": {"0": 1.5, "10000": 1.0},
                "coverage_unit": 1000000,
                "coverage_factor_enabled": True,
            })
            mock_2 = json.dumps({
                "base_premium_by_plan": {"standard": 500, "classic": 700},
                "age_factor": [{"min": 0, "max": 17, "factor": 0.8}, {"min": 18, "max": 35, "factor": 1.0}],
                "gender_factor": {"male": 1.1, "female": 1.0},
                "coverage_unit": 500000,
                "coverage_factor_enabled": True,
            })
            connection.exec_driver_sql(
                """
                INSERT INTO product_pricing_bindings
                (id, product_id, pricing_schema_id, adapter_id, external_product_code, api_code, field_mapping, mock_config, status)
                VALUES
                (?, 6, ?, ?, 'ZA_ZXES_2026', 'mock_trial', '{"plan_code":"packageCode","insured.age":"age"}', ?, 'active'),
                (?, 2, ?, ?, 'FOSUN_DW12', 'mock_trial', '{"plan_code":"packageCode","insured.age":"age"}', ?, 'active')
                """,
                (
                    self.binding_6_id, self.schema_6_id, self.adapter_6_id, mock_6,
                    self.binding_2_id, self.schema_2_id, self.adapter_2_id, mock_2,
                ),
            )
            connection.exec_driver_sql(
                """
                INSERT INTO rate_plans (id, product_id, plan_code, plan_name, rate_type, status)
                VALUES
                (?, 6, 'standard', '标准计划', 'age_band_plan_premium', 'active'),
                (?, 2, 'standard', '标准责任', 'per_10000_sum_assured', 'active')
                """,
                (uuid4().hex, uuid4().hex),
            )
            connection.exec_driver_sql(
                """
                INSERT INTO rate_table_items
                (id, product_id, plan_code, rate_type, age_min, age_max, gender, occupation_class, social_security, payment_period, coverage_period, coverage_amount, deductible, rate_value, premium, source_table, status)
                VALUES
                (?, 6, 'standard', 'age_band_plan_premium', 31, 50, 'all', 'all', 'yes', 'annual', '1y', 1000000, 10000, NULL, 600.00, '有社保1万免赔31-50岁', 'active'),
                (?, 2, 'standard', 'per_10000_sum_assured', 30, 30, 'female', 'all', 'all', '20y', 'lifetime', NULL, NULL, 78.000000, NULL, '女性30岁20年交终身费率', 'active')
                """,
                (uuid4().hex, uuid4().hex),
            )

        self.db_session = Session(self.engine)
        self.facade = AsyncSessionFacade(self.db_session)

        app = FastAPI()

        @app.exception_handler(ApplicationError)
        async def handle_app_error(_, exc: ApplicationError):
            return JSONResponse(
                status_code=exc.status_code,
                content={"code": exc.code, "message": exc.message},
            )

        app.include_router(pricing_router)
        app.dependency_overrides[get_pricing_service] = lambda: PricingService(self.facade)
        app.dependency_overrides[get_current_user_id] = lambda: self.current_user
        self.client = TestClient(app)

    def tearDown(self):
        self.db_session.close()
        self.engine.dispose()

    def test_configured_and_default_pricing_schema_and_inactive_product(self):
        configured = self.client.get("/api/v1/products/6/pricing-schema")
        self.assertEqual(configured.status_code, 200)
        cfg_data = configured.json()
        self.assertEqual(cfg_data["source"], "configured")
        self.assertEqual(cfg_data["schema_version"], "2026-06-09.v1")
        self.assertEqual(cfg_data['default_answers']['coverage.coverage_period'], '1y')

        fallback = self.client.get("/api/v1/products/23/pricing-schema")
        self.assertEqual(fallback.status_code, 200)
        fb_data = fallback.json()
        self.assertEqual(fb_data["source"], "category_default")
        age_field = next(f for f in fb_data["fields"] if f["key"] == "insured.age")
        self.assertEqual(age_field["min"], 50)
        self.assertEqual(age_field["max"], 80)
        self.assertGreaterEqual(fb_data["default_answers"]["insured.age"], 50)

        inactive = self.client.get("/api/v1/products/99/pricing-schema")
        self.assertEqual(inactive.status_code, 404)
        self.assertEqual(inactive.json()["code"], "PRODUCT_NOT_QUOTABLE")

        # 覆盖全四类险种默认 Schema 构建与默认值试算
        for pid in (13, 16, 19, 23):
            with self.subTest(product_id=pid):
                schema_res = self.client.get(f"/api/v1/products/{pid}/pricing-schema")
                self.assertEqual(schema_res.status_code, 200)
                schema_body = schema_res.json()
                self.assertEqual(schema_body["source"], "category_default")
                quote_res = self.client.post("/api/v1/quotes", json={
                    "product_id": pid,
                    "answers": schema_body["default_answers"],
                })
                self.assertEqual(quote_res.status_code, 201)
                self.assertGreater(Decimal(quote_res.json()["total_premium"]), Decimal("0"))

    def test_age_and_term_must_fit_both_product_and_schema(self):
        self.db_session.execute(text("UPDATE products SET target_group='18-50周岁' WHERE id=6"))
        self.db_session.commit()
        schema = self.client.get('/api/v1/products/6/pricing-schema').json()
        age = next(field for field in schema['fields'] if field['key'] == 'insured.age')
        self.assertEqual((age['min'], age['max']), (18, 50))
        for change in ({'insured.age': 17}, {'insured.age': 51}, {'coverage.coverage_period': 'lifetime'}):
            response = self.client.post('/api/v1/quotes', json={
                'product_id': 6, 'answers': {**schema['default_answers'], **change},
            })
            self.assertEqual(response.status_code, 422, response.text)

    def test_whole_life_and_unconfigured_life_cannot_default_to_one_year(self):
        schema = self.client.get('/api/v1/products/19/pricing-schema').json()
        self.assertEqual(schema['default_answers'].get('coverage.coverage_period'), 'lifetime')
        response = self.client.post('/api/v1/quotes', json={
            'product_id': 19, 'answers': {**schema['default_answers'], 'coverage.coverage_period': '1y'},
        })
        self.assertEqual(response.status_code, 422)
        self.db_session.execute(text("UPDATE products SET name='未知保障期限产品' WHERE id=19"))
        self.db_session.commit()
        self.assertEqual(self.client.get('/api/v1/products/19/pricing-schema').status_code, 422)

    def test_three_tier_pricing_modes_persistence_and_isolation(self):
        # 1. table 模式：众安尊享e生 35 岁有社保 1万免赔 100万保额命中 600 元
        table_res = self.client.post("/api/v1/quotes", json={
            "product_id": 6,
            "answers": {
                "plan_code": "standard",
                "insured.age": 35,
                "insured.social_security": "yes",
                "coverage.deductible": 10000,
                "coverage.coverage_amount": 1000000,
            },
        })
        self.assertEqual(table_res.status_code, 201)
        table_quote = table_res.json()
        self.assertEqual(table_quote["pricing_mode"], "table")
        self.assertEqual(Decimal(table_quote["total_premium"]), Decimal("600.00"))
        self.assertFalse(table_quote["expired"])

        # 2. per_10000_sum_assured 查表：达尔文12号 30岁女 50万 20年交 终身 = 50 * 78 = 3900
        ci_table_res = self.client.post("/api/v1/quotes", json={
            "product_id": 2,
            "answers": {
                "plan_code": "standard",
                "insured.age": 30,
                "insured.gender": "female",
                "insured.occupation_class": "1",
                "coverage.coverage_amount": 500000,
                "coverage.payment_period": "20y",
                "coverage.coverage_period": "lifetime",
            },
        })
        self.assertEqual(ci_table_res.status_code, 201)
        self.assertEqual(ci_table_res.json()["pricing_mode"], "table")
        self.assertEqual(Decimal(ci_table_res.json()["total_premium"]), Decimal("3900.00"))

        # 3. mock_adapter 模式：众安尊享e生 选 plus 升级版、无社保、0免赔、200万保额
        # 计算：460 * 1.6(35岁) * 1.3(无社保) * 1.5(0免赔) * 2.0(200万) = 2870.40
        adapter_res = self.client.post("/api/v1/quotes", json={
            "product_id": 6,
            "answers": {
                "plan_code": "plus",
                "insured.age": 35,
                "insured.social_security": "no",
                "coverage.deductible": 0,
                "coverage.coverage_amount": 2000000,
            },
        })
        self.assertEqual(adapter_res.status_code, 201)
        adapter_quote = adapter_res.json()
        self.assertEqual(adapter_quote["pricing_mode"], "mock_adapter")
        self.assertEqual(Decimal(adapter_quote["total_premium"]), Decimal("2870.40"))

        # 4. demo_formula 模式：产品 23 老年意外险无绑定表
        formula_low = self.client.post("/api/v1/quotes", json={
            "product_id": 23,
            "answers": {
                "plan_code": "basic",
                "insured.age": 55,
                "insured.occupation_class": "1-4",
                "coverage.coverage_amount": 300000,
            },
        })
        formula_high = self.client.post("/api/v1/quotes", json={
            "product_id": 23,
            "answers": {
                "plan_code": "premium",
                "insured.age": 68,
                "insured.occupation_class": "5-6",
                "coverage.coverage_amount": 1000000,
            },
        })
        self.assertEqual(formula_low.status_code, 201)
        self.assertEqual(formula_high.status_code, 201)
        self.assertEqual(formula_low.json()["pricing_mode"], "demo_formula")
        self.assertGreater(
            Decimal(formula_high.json()["total_premium"]),
            Decimal(formula_low.json()["total_premium"]),
        )

        # 5. 查询自己报价单与跨用户隔离
        quote_id = table_quote["id"]
        own_get = self.client.get(f"/api/v1/quotes/{quote_id}")
        self.assertEqual(own_get.status_code, 200)
        self.assertEqual(own_get.json()["id"], quote_id)

        self.current_user = self.other_user
        other_get = self.client.get(f"/api/v1/quotes/{quote_id}")
        self.assertEqual(other_get.status_code, 404)
        self.assertEqual(other_get.json()["code"], "QUOTE_NOT_FOUND")

    def test_quotes_require_authentication_without_override(self):
        app = FastAPI()

        @app.exception_handler(ApplicationError)
        async def handle_app_error(_, exc: ApplicationError):
            return JSONResponse(
                status_code=exc.status_code,
                content={"code": exc.code, "message": exc.message},
            )

        app.include_router(pricing_router)
        app.dependency_overrides[get_pricing_service] = lambda: PricingService(self.facade)
        client = TestClient(app)
        res = client.post("/api/v1/quotes", json={"product_id": 6, "answers": {}})
        self.assertEqual(res.status_code, 401)
        self.assertEqual(res.json()["code"], "UNAUTHORIZED")
        schema_res = client.get("/api/v1/products/6/pricing-schema")
        self.assertEqual(schema_res.status_code, 200)

    def test_invalid_pricing_params_returns_422(self):
        missing = self.client.post("/api/v1/quotes", json={
            "product_id": 6,
            "answers": {"plan_code": "standard"},
        })
        self.assertEqual(missing.status_code, 422)
        self.assertEqual(missing.json()["code"], "INVALID_PRICING_PARAMS")

        out_of_range = self.client.post("/api/v1/quotes", json={
            "product_id": 23,
            "answers": {
                "plan_code": "basic",
                "insured.age": 25,
                "insured.occupation_class": "1-4",
                "coverage.coverage_amount": 300000,
            },
        })
        self.assertEqual(out_of_range.status_code, 422)
        self.assertIn("不能小于 50", out_of_range.json()["message"])

    def test_rate_item_must_cover_the_whole_requested_occupation_range(self):
        from app.modules.pricing.engine import _matches_rate_item
        from app.modules.pricing.models import RateTableItem

        range_item = RateTableItem(
            product_id=10,
            plan_code="standard",
            rate_type="fixed_plan_premium",
            occupation_class="1-3",
            status="active",
        )
        single_item = RateTableItem(
            product_id=10,
            plan_code="standard",
            rate_type="fixed_plan_premium",
            occupation_class="2",
            status="active",
        )
        high_risk_item = RateTableItem(
            product_id=10,
            plan_code="standard",
            rate_type="fixed_plan_premium",
            occupation_class="5-6",
            status="active",
        )
        self.assertTrue(_matches_rate_item(range_item, {"insured.occupation_class": "2"})[0])
        self.assertTrue(_matches_rate_item(range_item, {"insured.occupation_class": "1-3"})[0])
        self.assertFalse(_matches_rate_item(single_item, {"insured.occupation_class": "1-4"})[0])
        self.assertFalse(_matches_rate_item(high_risk_item, {"insured.occupation_class": "1-4"})[0])


class PricingAgentToolsTests(unittest.IsolatedAsyncioTestCase):
    async def test_advisor_registers_pricing_tools_and_prompt_guidance(self):
        model, agent = object(), object()
        with (
            patch("app.agents.insurance_advisor.build_chat_model", return_value=model),
            patch("app.agents.insurance_advisor.create_agent", return_value=agent) as create,
            patch("app.agents.insurance_advisor.logger"),
        ):
            actual = init_insurance_advisor()
        self.assertIs(actual, agent)
        tools = create.call_args.kwargs["tools"]
        self.assertIn(get_product_pricing_schema, tools)
        self.assertIn(calculate_premium_quote, tools)
        self.assertIn("get_product_pricing_schema", SYSTEM_PROMPT)
        self.assertIn("calculate_premium_quote", SYSTEM_PROMPT)

    async def test_pricing_tools_invoke_service_and_handle_errors(self):
        fake_session = SimpleNamespace()

        @asynccontextmanager
        async def session_factory():
            yield fake_session

        now = datetime.now(timezone.utc)
        mock_quote = PremiumQuoteRead(
            id=UUID("11111111-1111-1111-1111-111111111111"),
            product_id=6,
            product_name="众安尊享e生",
            category="medical",
            insurer="众安保险",
            pricing_mode="table",
            schema_version="2026-06-09.v1",
            total_premium=Decimal("600.00"),
            answers={"plan_code": "standard"},
            breakdown=[QuoteBreakdownItem(label="标准档位保费", value="¥600.00", amount=Decimal("600.00"))],
            mode_description="基于产品结构化费率表精准查表试算",
            notes=[],
            expires_at=now,
            created_at=now,
        )
        fake_service = SimpleNamespace(
            get_pricing_schema=AsyncMock_or_coro(return_value={"product_id": 6, "fields": []}),
            create_quote=AsyncMock_or_coro(return_value=mock_quote),
        )
        runtime = ToolRuntime(
            state={}, context=InsuranceAgentContext(user_id=7), config={},
            stream_writer=lambda _: None, tool_call_id="quote-1", store=None,
        )
        with (
            patch("app.agents.tools.AsyncSessionFactory", session_factory),
            patch("app.agents.tools.PricingService", return_value=fake_service),
        ):
            schema_msg = await get_product_pricing_schema.ainvoke({
                "type": "tool_call",
                "name": get_product_pricing_schema.name,
                "id": "schema-1",
                "args": {"product_id": 6},
            })
            quote_msg = await calculate_premium_quote.ainvoke({
                "type": "tool_call",
                "name": calculate_premium_quote.name,
                "id": "quote-1",
                "args": {
                    "product_id": 6,
                    "answers": {"plan_code": "standard"},
                    "runtime": runtime,
                },
            })
        self.assertEqual(json.loads(schema_msg.content)["product_id"], 6)
        self.assertEqual(Decimal(str(json.loads(quote_msg.content)["total_premium"])), Decimal("600.00"))

    async def test_invalid_product_id_triggers_recoverable_tool_error(self):
        with patch("app.agents.tools.AsyncSessionFactory") as factory:
            result = await get_product_pricing_schema.ainvoke({
                "type": "tool_call",
                "name": get_product_pricing_schema.name,
                "id": "bad-id",
                "args": {"product_id": 0},
            })
        self.assertEqual(result.status, "error")
        self.assertIn("product_id", result.content)
        factory.assert_not_called()


def AsyncMock_or_coro(return_value):
    from unittest.mock import AsyncMock

    return AsyncMock(return_value=return_value)


if __name__ == "__main__":
    unittest.main()
