"""Offline regression tests for product queries and insurance-plan persistence."""

from contextlib import asynccontextmanager
import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain.tools import ToolRuntime
from langgraph.types import Command
from pydantic import ValidationError
from sqlalchemy.dialects import postgresql

from app.agents import orchestrator
from app.agents.schemas import InsuranceAgentContext
from app.agents.tools import (
    find_insurance_plan,
    query_candidate_products,
    query_product_clause,
    save_insurance_plan,
)
from app.modules.insurance_plan.exceptions import InvalidPlanProductsError
from app.modules.insurance_plan.schemas import InsurancePlanCreate
from app.modules.insurance_plan.service import InsurancePlanService
from app.modules.product.models import Product
from app.modules.product.router import get_product_service, router
from app.modules.product.service import ProductService
from collaboration_fixtures import reviewed_state, install_current_evidence_store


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
            list_candidates=AsyncMock(return_value=[]),
        )
        app = FastAPI()
        app.include_router(router)
        app.dependency_overrides[get_product_service] = lambda: self.service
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

    def test_invalid_candidate_parameters_are_rejected_before_service(self):
        for params in (
            {"limit_per_category": -1},
            {"limit_per_category": 0},
            {"limit_per_category": 101},
            {"premium_min": "-1"},
            {"premium_min": "1.005"},
            {"categories": "unknown"},
        ):
            with self.subTest(params=params):
                response = self.client.get(
                    "/api/v1/products/candidates", params={"categories": "medical", **params}
                )
                self.assertEqual(response.status_code, 422)
        self.service.list_candidates.assert_not_awaited()

    def test_candidate_limit_boundaries_are_accepted(self):
        for limit in (1, 100):
            with self.subTest(limit=limit):
                response = self.client.get(
                    "/api/v1/products/candidates",
                    params={"categories": "medical", "limit_per_category": limit, "premium_min": "100.01"},
                )
                self.assertEqual(response.status_code, 200)
                self.assertEqual(self.service.list_candidates.await_args.kwargs["limit_per_category"], limit)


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
    def setUp(self):
        self.clauses = install_current_evidence_store(self)

    async def test_service_validates_direct_call_before_querying_repository(self):
        service = ProductService(None)
        service.repository = SimpleNamespace(find_limited_by_category=AsyncMock(return_value=[]))
        with self.assertRaises(ValidationError):
            await service.list_candidates(["medical"], None, -1)
        service.repository.find_limited_by_category.assert_not_awaited()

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
        session = FakeSession([SimpleNamespace(id=1, status="inactive")])
        data = InsurancePlanCreate.model_validate(plan_payload({"product_id": 1}, {"product_id": 2}))
        with self.assertRaisesRegex(InvalidPlanProductsError, "不存在：2.*下架.*1"):
            await InsurancePlanService(session).create_plan(1, data)
        self.assertEqual(session.added, [])
        session.flush.assert_not_awaited()
        session.commit.assert_not_awaited()
        session.rollback.assert_awaited_once()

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

    async def test_save_tool_only_reads_and_confirm_rechecks_removed_products(self):
        runtime = ToolRuntime(
            state={}, context=InsuranceAgentContext(user_id=1), config={},
            stream_writer=lambda _: None, tool_call_id="save-plan", store=None,
        )
        payload = plan_payload({"product_id": 1})
        draft_session = FakeSession([
            SimpleNamespace(id=1, name="产品", category="medical", status="active"),
        ])

        @asynccontextmanager
        async def draft_session_factory():
            yield draft_session

        with patch("app.agents.tools.AsyncSessionFactory", draft_session_factory):
            command = await save_insurance_plan.ainvoke({
                "type": "tool_call", "name": save_insurance_plan.name, "id": "save-plan",
                "args": {"plan": payload, "runtime": runtime},
            })
        self.assertEqual(draft_session.added, [])
        draft_session.flush.assert_not_awaited()
        draft_session.commit.assert_not_awaited()
        self.assertIn("pending_plan", command.update)

        session = FakeSession([])

        @asynccontextmanager
        async def fake_session_factory():
            yield session

        with (
            patch.object(orchestrator, "interrupt", return_value={
                "action": "approve",
                "draft_id": command.update["pending_plan"]["_draft_id"],
            }),
            patch.object(orchestrator, "AsyncSessionFactory", fake_session_factory),
        ):
            decision_result = await orchestrator.confirm_plan_node(
                {**reviewed_state(command.update["pending_plan"]), "retry_after_reject": 0},
                SimpleNamespace(context=InsuranceAgentContext(user_id=1)),
            )
        self.assertIsInstance(decision_result, Command)
        self.assertEqual(decision_result.goto, "recommendation_plan")
        self.assertIsNone(decision_result.update["pending_plan"])
        self.assertEqual(decision_result.update["retry_after_reject"], 1)
        self.assertIn("产品不存在", decision_result.update["messages"][0].content)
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
            patch("app.agents.tools.ProductService", return_value=product_service),
            patch("app.agents.tools.InsurancePlanService", return_value=plan_service),
        ):
            candidates = await query_candidate_products.ainvoke({
                "type": "tool_call", "name": query_candidate_products.name, "id": "cand",
                "args": {"categories": ["medical"]},
            })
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


if __name__ == "__main__":
    unittest.main()
