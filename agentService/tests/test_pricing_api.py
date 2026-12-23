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
from tests.helpers.sqlite_schema import create_sqlite_tables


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
            create_sqlite_tables(
                connection,
                tables=(
                    "users",
                    "products",
                    "product_underwriting_rules",
                    "rate_table_files",
                    "rate_plans",
                    "rate_table_items",
                    "product_pricing_schemas",
                    "insurer_api_adapters",
                    "product_pricing_bindings",
                    "premium_quotes",
                ),
            )

            connection.exec_driver_sql(
                "INSERT INTO users (id, username, email) VALUES (11, 'owner', 'owner@example.com'), (22, 'other', 'other@example.com')"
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
            connection.exec_driver_sql("""
                INSERT INTO product_underwriting_rules
                (product_id, age_min, age_max, min_days, periods, occupation_options)
                VALUES
                (2, 0, 35, 28, '["to_70", "lifetime"]', '["1", "2", "3", "4"]'),
                (6, 0, 70, 30, '["1y"]', '[]'),
                (13, 0, 50, 28, '["to_70", "lifetime"]', '[]'),
                (16, 0, 70, 30, '["1y"]', '[]'),
                (19, 0, 60, 30, '["lifetime"]', '[]'),
                (23, 50, 80, 0, '["1y"]', '["1-4", "5-6"]'),
                (99, 18, 60, 0, '["1y"]', '[]')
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
        from datetime import date
        from app.modules.pricing.terms import ProductTerms, product_age_limits

        self.db_session.execute(text(
            "UPDATE products SET target_group='营销展示文案 0-99周岁' WHERE id=6"
        ))
        self.db_session.execute(text(
            "UPDATE product_underwriting_rules SET age_min=18, age_max=50, min_days=0 WHERE product_id=6"
        ))
        self.db_session.commit()
        schema = self.client.get('/api/v1/products/6/pricing-schema').json()
        age = next(field for field in schema['fields'] if field['key'] == 'insured.age')
        self.assertEqual((age['min'], age['max']), (18, 50))
        for change in ({'insured.age': 17}, {'insured.age': 51}, {'coverage.coverage_period': 'lifetime'}):
            response = self.client.post('/api/v1/quotes', json={
                'product_id': 6, 'answers': {**schema['default_answers'], **change},
            })
            self.assertEqual(response.status_code, 422, response.text)

        months_terms = ProductTerms.from_record(SimpleNamespace(
            age_min=0, age_max=17, min_days=0, min_months=6,
            amounts=[], periods=[], payments=[], deductible=None,
            match_payment=False, health_required=True, guardian_required=False, amount_label=None,
        ))
        limits = product_age_limits(SimpleNamespace(category='medical', target_group='0-99岁'), months_terms)
        self.assertEqual((limits.minimum, limits.maximum, limits.min_months), (0, 17, 6))
        self.assertFalse(limits.old_enough(date(2026, 2, 1), date(2026, 7, 31)))
        self.assertTrue(limits.old_enough(date(2026, 2, 1), date(2026, 8, 1)))

    def test_whole_life_and_unconfigured_life_cannot_default_to_one_year(self):
        schema = self.client.get('/api/v1/products/19/pricing-schema').json()
        self.assertEqual(schema['default_answers'].get('coverage.coverage_period'), 'lifetime')
        response = self.client.post('/api/v1/quotes', json={
            'product_id': 19, 'answers': {**schema['default_answers'], 'coverage.coverage_period': '1y'},
        })
        self.assertEqual(response.status_code, 422)
        self.db_session.execute(text("UPDATE product_underwriting_rules SET periods='[]' WHERE product_id=19"))
        self.db_session.commit()
        self.assertEqual(self.client.get('/api/v1/products/19/pricing-schema').status_code, 422)
        self.db_session.execute(text("DELETE FROM product_underwriting_rules WHERE product_id=19"))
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
        from app.agents.dependencies import agent_deps_scope

        with agent_deps_scope(
            session_factory=session_factory,
            pricing_service_builder=lambda _session: fake_service,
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
        from unittest.mock import Mock
        from app.agents.dependencies import agent_deps_scope

        factory = Mock()
        with agent_deps_scope(session_factory=factory):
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


class PricingSplitAndCatalogCacheTests(unittest.IsolatedAsyncioTestCase):
    def test_engine_reexports_split_schema_and_calculator_modules(self):
        from app.modules.pricing import calculator, engine, schema_builder

        self.assertIs(engine.build_schema_read, schema_builder.build_schema_read)
        self.assertIs(
            engine.validate_and_normalize_answers,
            schema_builder.validate_and_normalize_answers,
        )
        self.assertIs(engine.calculate_demo_formula, calculator.calculate_demo_formula)
        self.assertIs(
            engine.try_calculate_from_rate_table,
            calculator.try_calculate_from_rate_table,
        )

    async def test_catalog_cache_caches_postgres_sessions_and_isolates_sqlite(self):
        from app.modules.pricing.catalog_cache import clear_catalog_cache
        from app.modules.pricing.repository import PricingRepository
        from app.modules.product.models import Product
        from app.modules.product.repository import ProductRepository

        def fake_product(pid: int) -> Product:
            return Product(
                id=pid,
                name="安心重疾保",
                clause_name="条款.pdf",
                category="critical_illness",
                insurer="安心保",
                status="active",
            )

        class FakeScalarResult(list):
            def all(self):
                return list(self)

        def fake_session(dialect_name: str):
            scalar_calls = 0
            scalars_calls = 0

            async def scalar(_stmt):
                nonlocal scalar_calls
                scalar_calls += 1
                return fake_product(9)

            async def scalars(stmt):
                nonlocal scalars_calls
                scalars_calls += 1
                if "product_underwriting_rules" in str(stmt):
                    rows = [
                        SimpleNamespace(
                            product_id=9,
                            age_min=18,
                            age_max=55,
                            min_days=0,
                            min_months=0,
                            amounts=[500000],
                            periods=["20y"],
                            payments=["20y"],
                            occupation_options=["1-4"],
                            deductible=None,
                            match_payment=False,
                            health_required=True,
                            guardian_required=False,
                            amount_label=None,
                        )
                    ]
                    return FakeScalarResult(rows)
                rows = [fake_product(9)]
                return FakeScalarResult(rows)

            session = SimpleNamespace(
                get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name=dialect_name)),
                scalar=scalar,
                scalars=scalars,
            )
            return session, lambda: (scalar_calls, scalars_calls)

        clear_catalog_cache()
        try:
            # SQLite 会话绝不走共享缓存，保证测试用例隔离
            sqlite_session, sqlite_counts = fake_session("sqlite")
            await PricingRepository(sqlite_session).get_active_product(9)
            await PricingRepository(sqlite_session).get_active_product(9)
            self.assertEqual(sqlite_counts()[0], 2)

            # PostgreSQL 会话命中 product / category / underwriting_rules 缓存
            pg_session, pg_counts = fake_session("postgresql")
            p1 = await PricingRepository(pg_session).get_active_product(9)
            p2 = await PricingRepository(pg_session).get_active_product(9)
            self.assertIsNotNone(p1)
            self.assertIsNot(p1, p2)
            self.assertEqual(pg_counts()[0], 1)

            cats1 = await ProductRepository(pg_session).find_by_category("critical_illness")
            cats2 = await ProductRepository(pg_session).find_by_category("critical_illness")
            self.assertEqual(len(cats1), 1)
            self.assertIsNot(cats1[0], cats2[0])

            r1 = await PricingRepository(pg_session).load_underwriting_rules([9])
            r2 = await PricingRepository(pg_session).load_underwriting_rules([9])
            self.assertEqual(r1[9].age_max, 55)
            self.assertIsNot(r1, r2)
            self.assertEqual(pg_counts()[1], 2)

            clear_catalog_cache()
            await PricingRepository(pg_session).get_active_product(9)
            self.assertEqual(pg_counts()[0], 2)
        finally:
            clear_catalog_cache()


if __name__ == "__main__":
    unittest.main()
