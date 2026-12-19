"""Offline regression tests for product queries and insurance-plan persistence."""

import asyncio
from contextlib import asynccontextmanager
import json
import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain.tools import ToolRuntime
from langgraph.graph import END
from langgraph.types import Command
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql

from app.agents.schemas import InsuranceAgentContext
from app.agents.tools import (
    clause_ref_scope,
    find_insurance_plan,
    query_candidate_products,
    query_product_clause,
    resolve_product_by_name,
    save_insurance_plan,
)
from app.agents.workflows import plan as plan_workflow
from app.modules.insurance_plan.exceptions import InvalidPlanProductsError
from app.modules.insurance_plan.schemas import InsurancePlanCreate
from app.modules.insurance_plan.service import InsurancePlanService
from app.modules.product.models import Product
from app.modules.product.router import (
    get_product_service,
    get_recommendation_service,
    router,
)
from app.modules.product.service import ProductService
from app.usecases.recommendation import CandidateRecommendationService


def plan_payload(*items, **extra):
    return {
        "plan_name": "测试方案",
        "items": [
            {"product_name": "产品", "category": "medical", **item}
            for item in items
        ],
        **extra,
    }


class FakeSession:
    def __init__(self, products):
        self.products = products
        self.added = []
        self.statements = []
        self.flush = AsyncMock()
        self.commit = AsyncMock()
        self.rollback = AsyncMock()

    async def scalars(self, statement):
        self.statements.append(statement)
        return SimpleNamespace(all=lambda: self.products)

    @asynccontextmanager
    async def begin(self):
        try:
            yield self
            await self.commit()
        except BaseException:
            await self.rollback()
            raise

    def add(self, obj):
        obj.id = uuid4()
        self.added.append(obj)

    def add_all(self, objects):
        self.added.extend(objects)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class ProductHttpTests(unittest.TestCase):
    def setUp(self):
        self.service = SimpleNamespace(
            list_products=AsyncMock(return_value=[]),
        )
        self.recommendation_service = SimpleNamespace(
            list_candidates=AsyncMock(return_value=[]),
        )
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_product_service] = lambda: self.service
        app.dependency_overrides[get_recommendation_service] = lambda: self.recommendation_service
        self.client = TestClient(app, raise_server_exceptions=False)
        self.addCleanup(self.client.close)

    def test_nullable_product_fields_return_success(self):
        self.service.list_products.return_value = [
            Product(
                id=1, name="产品", clause_name="产品.pdf", category="medical",
                insurer="保险公司", image_url=None, description=None, highlights=None,
                min_premium=None, max_premium=None, target_group=None, status="active",
            )
        ]
        response = self.client.get("/api/v1/products")
        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.json()[0]["highlights"])
        self.assertIsNone(response.json()[0]["image_url"])
        self.service.list_by_ids = AsyncMock(return_value=self.service.list_products.return_value)
        self.assertEqual(self.client.get("/api/v1/products/1").json()["id"], 1)
        self.service.list_by_ids.assert_awaited_once_with([1])
        self.service.list_products.return_value[0].status = "inactive"
        self.assertEqual(self.client.get("/api/v1/products/1").status_code, 404)

    def test_invalid_candidate_parameters_are_rejected_before_service(self):
        for params in (
            {"limit_per_category": -1},
            {"limit_per_category": 0},
            {"limit_per_category": 101},
            {"insured_age": -1},
            {"insured_age": 106},
            {"premium_min": "-1"},
            {"premium_min": "1.005"},
            {"categories": "unknown"},
        ):
            with self.subTest(params=params):
                response = self.client.get(
                    "/api/v1/products/candidates", params={"categories": "medical", **params}
                )
                self.assertEqual(response.status_code, 422)
        self.recommendation_service.list_candidates.assert_not_awaited()

    def test_candidate_limit_boundaries_are_accepted(self):
        for limit in (1, 100):
            with self.subTest(limit=limit):
                response = self.client.get(
                    "/api/v1/products/candidates",
                    params={"categories": "medical", "limit_per_category": limit, "premium_min": "100.01"},
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(self.recommendation_service.list_candidates.await_args.kwargs["limit_per_category"], limit)


class PlanSchemaTests(unittest.TestCase):
    def test_duplicate_products_are_rejected(self):
        with self.assertRaisesRegex(ValidationError, "重复"):
            InsurancePlanCreate.model_validate(plan_payload({"product_id": 1}, {"product_id": 1}))

    def test_new_plan_cannot_claim_an_existing_insured_status(self):
        with self.assertRaises(ValidationError):
            InsurancePlanCreate.model_validate(plan_payload({"product_id": 1}, status="insured"))
        self.assertEqual(InsurancePlanCreate.model_validate(plan_payload({"product_id": 1})).status, "uninsured")

    def test_invalid_budget_precision_and_range_are_rejected(self):
        for budget in ("1.005", "-0.01", "1000000000000.00"):
            with self.subTest(budget=budget), self.assertRaises(ValidationError):
                InsurancePlanCreate.model_validate(plan_payload({"product_id": 1, "annual_premium_budget": budget}))

    def test_total_budget_cannot_overflow_database_precision(self):
        with self.assertRaisesRegex(ValidationError, "总预算"):
            InsurancePlanCreate.model_validate(plan_payload(
                {"product_id": 1, "annual_premium_budget": "999999999999.99"},
                {"product_id": 2, "annual_premium_budget": "0.01"},
            ))


class BusinessAsyncTests(unittest.IsolatedAsyncioTestCase):
    async def test_service_validates_direct_call_before_querying_repository(self):
        service = CandidateRecommendationService(None)
        service.product_service = SimpleNamespace(
            list_products=AsyncMock(return_value=[]),
            list_active_ordered=AsyncMock(return_value=[]),
        )
        with self.assertRaises(ValidationError):
            await service.list_candidates(["medical"], None, -1)
        service.product_service.list_products.assert_not_awaited()
        service.product_service.list_active_ordered.assert_not_awaited()

    async def test_valid_plan_locks_products_and_keeps_exact_total(self):
        session = FakeSession([
            SimpleNamespace(id=1, name="产品", category="medical", status="active"),
            SimpleNamespace(id=2, name="产品", category="medical", status="active"),
        ])
        data = InsurancePlanCreate.model_validate(plan_payload(
            {"product_id": 1, "annual_premium_budget": "0.10"},
            {"product_id": 2, "annual_premium_budget": "0.20"},
        ))
        plan_id = await InsurancePlanService(session).create_plan(1, data)
        plan, *items = session.added
        self.assertEqual(plan_id, plan.id)
        self.assertEqual(plan.status, "uninsured")
        self.assertEqual(plan.annual_premium_budget, Decimal("0.30"))
        self.assertEqual(plan.annual_premium_budget, sum(item.annual_premium_budget for item in items))
        self.assertEqual(len(session.statements), 1)
        sql = str(session.statements[0].compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
        self.assertIn("FOR SHARE", sql)
        self.assertIn("products.id IN (1, 2)", sql)
        session.commit.assert_awaited_once()
        session.rollback.assert_not_awaited()

    async def test_invalid_products_are_rejected_before_writing_and_rolled_back(self):
        session = FakeSession([SimpleNamespace(id=1, name="产品", category="medical", status="inactive")])
        data = InsurancePlanCreate.model_validate(plan_payload({"product_id": 1}, {"product_id": 2}))
        with self.assertRaisesRegex(InvalidPlanProductsError, "不存在：2.*下架.*1"):
            await InsurancePlanService(session).create_plan(1, data)
        self.assertEqual(session.added, [])
        session.flush.assert_not_awaited()
        session.commit.assert_not_awaited()
        session.rollback.assert_awaited_once()

    async def test_mismatched_product_name_or_category_is_rejected_on_save_and_before_confirm(self):
        real_product = SimpleNamespace(
            id=1,
            name="达尔文12号重大疾病保险",
            category="critical_illness",
            status="active",
        )
        session = FakeSession([real_product])
        mismatched = InsurancePlanCreate.model_validate(
            plan_payload({
                "product_id": 1,
                "product_name": "众安尊享e生百万医疗险",
                "category": "medical",
            })
        )
        with self.assertRaisesRegex(InvalidPlanProductsError, "信息不一致.*达尔文12号重大疾病保险"):
            await InsurancePlanService(session).create_plan(1, mismatched)
        self.assertEqual(session.added, [])
        session.rollback.assert_awaited_once()

        @asynccontextmanager
        async def fake_session_factory():
            yield FakeSession([real_product])

        with (
            patch.object(plan_workflow, "AsyncSessionFactory", fake_session_factory),
            patch.object(plan_workflow, "interrupt") as interrupt_mock,
        ):
            pre_result = await plan_workflow.validate_plan_node(
                {
                    "pending_draft": {
                        "kind": "plan",
                        "payload": mismatched.model_dump(mode="json"),
                        "draft_id": None,
                    },
                    "retry_state": {"kind": "plan_rework", "count": 0, "hint": None},
                }
            )
        interrupt_mock.assert_not_called()
        self.assertIsInstance(pre_result, Command)
        self.assertEqual(pre_result.goto, "recommendation_plan")
        self.assertIsNone(pre_result.update["pending_draft"])
        self.assertNotIn("messages", pre_result.update)
        self.assertEqual(pre_result.update["retry_state"]["kind"], "plan_rework")
        self.assertEqual(pre_result.update["retry_state"]["count"], 1)
        self.assertIn("信息不一致", pre_result.update["retry_state"]["hint"])

    async def test_validate_plan_without_draft_clears_fields_and_stops(self):
        result = await plan_workflow.validate_plan_node({"pending_draft": None})
        self.assertIsInstance(result, Command)
        self.assertEqual(result.goto, END)
        self.assertIsNone(result.update["pending_draft"])

    async def test_validate_plan_node_issues_draft_id_and_normalizes_valid_plan(self):
        real_product = SimpleNamespace(
            id=1,
            name="达尔文12号重大疾病保险",
            category="critical_illness",
            status="active",
        )

        @asynccontextmanager
        async def fake_session_factory():
            yield FakeSession([real_product])

        draft = plan_payload({
            "product_id": 1,
            "product_name": " 达尔文12号重大疾病保险 ",
            "category": "critical_illness",
        })
        with patch.object(plan_workflow, "AsyncSessionFactory", fake_session_factory):
            result = await plan_workflow.validate_plan_node(
                {"pending_draft": {"kind": "plan", "payload": draft, "draft_id": None}}
            )

        self.assertIsInstance(result, Command)
        self.assertEqual(result.goto, "confirm_plan")
        self.assertTrue(result.update["pending_draft"]["draft_id"])
        self.assertEqual(
            result.update["pending_draft"]["payload"]["items"][0]["product_name"],
            "达尔文12号重大疾病保险",
        )

    async def test_candidate_tool_returns_a_correctable_validation_error(self):
        with patch("app.agents.tools.AsyncSessionFactory") as factory:
            result = await query_candidate_products.ainvoke({
                "type": "tool_call", "name": query_candidate_products.name, "id": "bad-query",
                "args": {"categories": ["medical"], "limit_per_category": -1},
            })
        self.assertEqual(result.status, "error")
        self.assertIn("limit_per_category", result.content)
        self.assertIn("修正", result.content)
        factory.assert_not_called()

    async def test_save_tool_creates_draft_and_confirm_rejects_invalid_products(self):
        runtime = ToolRuntime(
            state={}, context=InsuranceAgentContext(user_id=1), config={},
            stream_writer=lambda _: None, tool_call_id="save-plan", store=None,
        )
        payload = plan_payload({"product_id": 1})
        with patch("app.agents.tools.AsyncSessionFactory") as factory:
            command = await save_insurance_plan.ainvoke({
                "type": "tool_call", "name": save_insurance_plan.name, "id": "save-plan",
                "args": {"plan": payload, "runtime": runtime},
            })
        factory.assert_not_called()
        self.assertIn("pending_draft", command.update)

        session = FakeSession([])
        session.scalar = AsyncMock(return_value=SimpleNamespace(plan_id=None))

        @asynccontextmanager
        async def fake_session_factory():
            yield session

        with (
            patch.object(plan_workflow, "interrupt", return_value={"action": "approve"}),
            patch.object(plan_workflow, "AsyncSessionFactory", fake_session_factory),
        ):
            decision_result = await plan_workflow.confirm_plan_node(
                {
                    "pending_draft": {
                        "kind": "plan",
                        "payload": command.update["pending_draft"]["payload"],
                        "draft_id": str(uuid4()),
                    },
                    "retry_state": {"kind": "plan_rework", "count": 0, "hint": None},
                },
                SimpleNamespace(context=InsuranceAgentContext(user_id=1, thread_id=uuid4())),
            )
        self.assertIsInstance(decision_result, Command)
        self.assertEqual(decision_result.goto, "recommendation_plan")
        self.assertIsNone(decision_result.update["pending_draft"])
        self.assertEqual(decision_result.update["retry_state"]["kind"], "plan_rework")
        self.assertEqual(decision_result.update["retry_state"]["count"], 1)
        self.assertIn("产品不存在", decision_result.update["retry_state"]["hint"])
        self.assertEqual(session.added, [])
        session.rollback.assert_awaited_once()

    async def test_clause_tool_validates_k_range(self):
        for bad_k in (0, -1, 11):
            with self.subTest(k=bad_k):
                result = await query_product_clause.ainvoke({
                    "type": "tool_call", "name": query_product_clause.name,
                    "id": f"bad-k-{bad_k}",
                    "args": {"query": "等待期", "product_id": 1, "k": bad_k},
                })
                self.assertEqual(result.status, "error")
                self.assertIn("k", result.content)

    async def test_candidate_and_find_tools_safe_outside_stream_context(self):
        fake_session = FakeSession([])

        @asynccontextmanager
        async def session_factory():
            yield fake_session

        product_service = SimpleNamespace(list_candidates=AsyncMock(return_value=[
            Product(
                id=1, name="产品A", clause_name="a.pdf", category="medical",
                insurer="保险A", image_url=None, description=None, highlights=None,
                min_premium=None, max_premium=None, target_group=None, status="active",
            )
        ]))
        plan_service = SimpleNamespace(find_plan=AsyncMock(return_value=[]))
        runtime = ToolRuntime(
            state={}, context=InsuranceAgentContext(user_id=1), config={},
            stream_writer=lambda _: None, tool_call_id="find-plan", store=None,
        )
        with (
            patch("app.agents.tools.AsyncSessionFactory", session_factory),
            patch("app.agents.tools.CandidateRecommendationService", return_value=product_service),
            patch("app.agents.tools.build_insurance_plan_service", return_value=plan_service),
        ):
            candidates = await query_candidate_products.ainvoke({
                "type": "tool_call", "name": query_candidate_products.name, "id": "cand",
                "args": {"categories": ["medical"], "insured_age": 75},
            })
            self.assertEqual(product_service.list_candidates.await_args.kwargs["insured_age"], 75)
            plans = await find_insurance_plan.ainvoke({
                "type": "tool_call", "name": find_insurance_plan.name, "id": "find",
                "args": {"runtime": runtime},
            })
        self.assertEqual(len(json_loads := __import__("json").loads(candidates.content)), 1)
        self.assertEqual(json_loads[0]["name"], "产品A")
        self.assertEqual(plans.content, [])

    async def test_duplicate_plan_tool_input_is_recoverable_without_database(self):
        runtime = ToolRuntime(
            state={}, context=InsuranceAgentContext(user_id=1), config={},
            stream_writer=lambda _: None, tool_call_id="duplicate-plan", store=None,
        )
        with patch("app.agents.tools.AsyncSessionFactory") as factory:
            result = await save_insurance_plan.ainvoke({
                "type": "tool_call", "name": save_insurance_plan.name, "id": "duplicate-plan",
                "args": {"plan": plan_payload({"product_id": 1}, {"product_id": 1}), "runtime": runtime},
            })
        self.assertEqual(result.status, "error")
        self.assertIn("重复", result.content)
        factory.assert_not_called()

    async def test_clause_tool_allocates_unique_refs_across_multiple_and_concurrent_calls(self):
        chunks_by_product = {
            1: [
                SimpleNamespace(product_id=1, clause_name="产品1条款.pdf", section_path=["等待期"], content="等待期90天"),
                SimpleNamespace(product_id=1, clause_name="产品1条款.pdf", section_path=["免责"], content="免责条款A"),
            ],
            2: [
                SimpleNamespace(product_id=2, clause_name="产品2条款.pdf", section_path=["等待期"], content="等待期180天"),
                SimpleNamespace(product_id=2, clause_name="产品2条款.pdf", section_path=["身故"], content="身故保障B"),
            ],
            3: [],
            4: [
                SimpleNamespace(product_id=4, clause_name="产品4条款.pdf", section_path=["报销"], content="报销比例100%"),
            ],
        }
        emitted: list[dict] = []

        async def fake_retrieve(query: str, k: int, product_id: int):
            await asyncio.sleep(0)
            return chunks_by_product[product_id]

        with (
            patch("app.rag.retriever", SimpleNamespace(retrieve=fake_retrieve)),
            patch("app.agents.tools.emit_additional_info", side_effect=emitted.append),
        ):
            with clause_ref_scope():
                first = await query_product_clause.ainvoke({
                    "type": "tool_call", "name": query_product_clause.name, "id": "c1",
                    "args": {"query": "等待期", "product_id": 1},
                })
                empty = await query_product_clause.ainvoke({
                    "type": "tool_call", "name": query_product_clause.name, "id": "c-empty",
                    "args": {"query": "不存在", "product_id": 3},
                })
                concurrent = await asyncio.gather(
                    query_product_clause.ainvoke({
                        "type": "tool_call", "name": query_product_clause.name, "id": "c2",
                        "args": {"query": "等待期", "product_id": 2},
                    }),
                    query_product_clause.ainvoke({
                        "type": "tool_call", "name": query_product_clause.name, "id": "c4",
                        "args": {"query": "报销", "product_id": 4},
                    }),
                )

            standalone = await query_product_clause.ainvoke({
                "type": "tool_call", "name": query_product_clause.name, "id": "c-standalone",
                "args": {"query": "等待期", "product_id": 2},
            })

        first_sources = json.loads(first.content)
        self.assertEqual(list(first_sources.keys()), ["ref-001", "ref-002"])
        self.assertEqual(empty.content, "没有查询到相关保险条款。")

        concurrent_sources = {}
        for msg in concurrent:
            concurrent_sources.update(json.loads(msg.content))
        self.assertEqual(sorted(concurrent_sources.keys()), ["ref-003", "ref-004", "ref-005"])

        merged_emitted = {}
        for payload in emitted[:3]:
            merged_emitted.update(payload)
        self.assertEqual(
            sorted(merged_emitted.keys()),
            ["ref-001", "ref-002", "ref-003", "ref-004", "ref-005"],
        )
        self.assertEqual(
            {item["product_id"] for item in merged_emitted.values()},
            {1, 2, 4},
        )

        # 脱离作用域的独立调用重新从 ref-001 开始，互不串扰
        standalone_sources = json.loads(standalone.content)
        self.assertEqual(list(standalone_sources.keys()), ["ref-001", "ref-002"])


class ProductNameResolutionTests(unittest.IsolatedAsyncioTestCase):
    """按产品名称、简称或条款名反查 product_id 的工具回归。"""

    def setUp(self):
        self.products = [
            Product(
                id=7, name="中英人寿福满佳C款（悦享版）",
                clause_name="中英人寿福满佳C款(悦享版)终身寿险分红型条款.pdf",
                category="life", insurer="中英人寿", image_url=None,
                description="成长型分红险", highlights=["终身寿险"],
                min_premium=Decimal("10000.00"), max_premium=None,
                target_group=None, status="active",
            ),
            Product(
                id=6, name="众安尊享e生百万医疗险2026版",
                clause_name="众安尊享e生百万医疗险2026版条款.pdf",
                category="medical", insurer="众安保险", image_url=None,
                description="百万医疗险", highlights=["百万医疗"],
                min_premium=Decimal("255.00"), max_premium=Decimal("1420.00"),
                target_group=None, status="active",
            ),
            Product(
                id=22, name="行者无忧综合意外险（尊享版）",
                clause_name="安和财险行者无忧综合意外险尊享版条款.md",
                category="accident", insurer="安和财险", image_url=None,
                description=None, highlights=None,
                min_premium=None, max_premium=None,
                target_group=None, status="active",
            ),
        ]

    async def _resolve(self, name, limit=5):
        product_service = SimpleNamespace(
            list_products=AsyncMock(return_value=self.products)
        )

        @asynccontextmanager
        async def session_factory():
            yield FakeSession([])

        with (
            patch("app.agents.tools.AsyncSessionFactory", session_factory),
            patch("app.agents.tools.ProductService", return_value=product_service),
        ):
            return await resolve_product_by_name.ainvoke({
                "type": "tool_call", "name": resolve_product_by_name.name,
                "id": "resolve-name", "args": {"name": name, "limit": limit},
            })

    def _payload(self, result):
        return json.loads(result.content)

    async def test_resolves_short_name_with_fullwidth_parentheses(self):
        payload = self._payload(await self._resolve("福满佳C款悦享版"))
        self.assertEqual(payload["matched"], 1)
        self.assertEqual(len(payload["products"]), 1)
        hit = payload["products"][0]
        self.assertEqual(hit["product_id"], 7)
        self.assertEqual(hit["name"], "中英人寿福满佳C款（悦享版）")
        self.assertEqual(hit["match_type"], "exact")
        self.assertIn("唯一匹配", payload["message"])

    async def test_resolves_abbreviated_name_by_ordered_subsequence(self):
        payload = self._payload(await self._resolve("尊享e生2026"))
        self.assertEqual(payload["matched"], 1)
        hit = payload["products"][0]
        self.assertEqual(hit["product_id"], 6)
        self.assertEqual(hit["clause_name"], "众安尊享e生百万医疗险2026版条款.pdf")
        self.assertEqual(hit["match_type"], "fuzzy")

    async def test_matches_clause_name_and_insurer(self):
        clause_hit = self._payload(await self._resolve("终身寿险分红型条款"))
        self.assertEqual(clause_hit["products"][0]["product_id"], 7)
        insurer_hit = self._payload(await self._resolve("众安保险"))
        self.assertEqual(insurer_hit["products"][0]["product_id"], 6)

    async def test_returns_multiple_candidates_when_ambiguous(self):
        payload = self._payload(await self._resolve("尊享"))
        self.assertEqual(payload["matched"], 2)
        self.assertEqual(
            {item["product_id"] for item in payload["products"]}, {6, 22}
        )
        self.assertIn("确认", payload["message"])

    async def test_returns_empty_for_unknown_name(self):
        payload = self._payload(await self._resolve("不存在的产品XYZ"))
        self.assertEqual(payload["matched"], 0)
        self.assertEqual(payload["products"], [])
        self.assertIn("未匹配", payload["message"])

    async def test_returns_only_lightweight_fields(self):
        payload = self._payload(await self._resolve("福满佳C款悦享版"))
        self.assertEqual(
            set(payload["products"][0]),
            {
                "product_id", "name", "clause_name", "insurer",
                "category", "status", "match_type",
            },
        )

    async def test_limit_truncates_candidates_but_keeps_total_count(self):
        payload = self._payload(await self._resolve("尊享", limit=1))
        self.assertEqual(payload["matched"], 2)
        self.assertEqual(len(payload["products"]), 1)

    async def test_invalid_limit_is_a_correctable_validation_error(self):
        with patch("app.agents.tools.AsyncSessionFactory") as factory:
            result = await resolve_product_by_name.ainvoke({
                "type": "tool_call", "name": resolve_product_by_name.name,
                "id": "bad-limit", "args": {"name": "福满佳", "limit": 0},
            })
        self.assertEqual(result.status, "error")
        self.assertIn("limit", result.content)
        self.assertIn("修正", result.content)
        factory.assert_not_called()

    async def test_exact_match_is_not_diluted_by_fuzzy_subsequence_candidates(self):
        self.products.extend([
            Product(
                id=1, name="达尔文宝贝计划12号",
                clause_name="信美相互星辰守护B款少儿重疾险条款.pdf",
                category="critical_illness", insurer="信美人寿相互保险社", image_url=None,
                description=None, highlights=None,
                min_premium=None, max_premium=None, target_group=None, status="active",
            ),
            Product(
                id=2, name="达尔文12号重大疾病保险",
                clause_name="复星联合优选K重疾险(达尔文12号)条款.pdf",
                category="critical_illness", insurer="复星联合健康保险", image_url=None,
                description=None, highlights=None,
                min_premium=None, max_premium=None, target_group=None, status="active",
            ),
        ])
        payload = self._payload(await self._resolve("达尔文12号"))
        self.assertEqual(payload["matched"], 1)
        self.assertEqual(len(payload["products"]), 1)
        self.assertEqual(payload["products"][0]["product_id"], 2)
        self.assertEqual(payload["products"][0]["match_type"], "exact")
        self.assertIn("唯一匹配", payload["message"])

    async def test_product_name_cache_reuses_snapshot_until_cleared(self):
        from app.agents import tools

        tools.clear_product_name_cache()
        self.addCleanup(tools.clear_product_name_cache)

        list_mock = AsyncMock(return_value=self.products)
        product_service = SimpleNamespace(list_products=list_mock)
        fake_service_cls = lambda _session: product_service

        @asynccontextmanager
        async def session_factory():
            yield FakeSession([])

        with (
            patch.object(tools, "AsyncSessionFactory", session_factory),
            patch.object(tools, "_DEFAULT_SESSION_FACTORY", session_factory),
            patch.object(tools, "ProductService", fake_service_cls),
            patch.object(tools, "_DEFAULT_PRODUCT_SERVICE", fake_service_cls),
        ):
            first = self._payload(await resolve_product_by_name.ainvoke({
                "type": "tool_call", "name": resolve_product_by_name.name,
                "id": "cache-1", "args": {"name": "福满佳C款悦享版"},
            }))
            second = self._payload(await resolve_product_by_name.ainvoke({
                "type": "tool_call", "name": resolve_product_by_name.name,
                "id": "cache-2", "args": {"name": "尊享e生2026"},
            }))
            self.assertEqual(first["products"][0]["product_id"], 7)
            self.assertEqual(second["products"][0]["product_id"], 6)
            self.assertEqual(list_mock.await_count, 1)

            tools.clear_product_name_cache()
            await resolve_product_by_name.ainvoke({
                "type": "tool_call", "name": resolve_product_by_name.name,
                "id": "cache-3", "args": {"name": "福满佳C款悦享版"},
            })
            self.assertEqual(list_mock.await_count, 2)


if __name__ == "__main__":
    unittest.main()
