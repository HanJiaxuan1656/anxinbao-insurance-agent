"""Offline regressions for citation identity and the plan users actually confirm."""

import json
import re
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import UUID

from langchain.tools import ToolRuntime
from langchain_core.messages import ToolMessage
from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

from app.agents.schemas import InsuranceAgentContext
from app.agents.tools import query_product_clause, save_insurance_plan
from app.modules.insurance_plan.exceptions import InvalidPlanProductsError
from app.modules.insurance_plan.schemas import InsurancePlanCreate
from app.modules.insurance_plan.service import InsurancePlanService
from tests.collaboration_fixtures import fixture_clause_chunk, install_current_evidence_store


class ClauseReferenceIdentityTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.clauses = install_current_evidence_store(self)

    async def test_two_clause_queries_keep_all_sources_when_merged_in_one_answer(self):
        from app.rag import retriever

        chunks = []
        for number, name, content in ((1, 'medical.pdf', '等待期90天'), (2, 'accident.pdf', '等待期30天')):
            row = fixture_clause_chunk(product_id=number, clause_name=name, section_path=['等待期'], content=content)
            row.id, row.revision_id = UUID(int=number), UUID(int=100 + number)
            self.clauses.register(row)
            chunks.append([row])
        outputs = []
        with patch.object(retriever, "retrieve", AsyncMock(side_effect=chunks)):
            for product_id in (1, 2):
                message = await query_product_clause.ainvoke({
                    "type": "tool_call", "name": query_product_clause.name,
                    "id": f"clause-{product_id}",
                    "args": {"query": "等待期", "product_id": product_id},
                })
                outputs.append(json.loads(message.content))

        # This is the same merge boundary consumed by ChatService and the UI.
        merged = {}
        for sources in outputs:
            merged.update(sources)
        self.assertEqual(len(merged), 2, "different tool calls must not overwrite citations")
        self.assertEqual({source["product_id"] for source in merged.values()}, {1, 2})
        self.assertEqual({source.get("revision_id") for source in merged.values()},
                         {str(UUID(int=101)), str(UUID(int=102))})
        self.assertTrue(all(re.fullmatch(r"ref-\d+", key) for key in merged))
        self.assertEqual({source.get('page_number') for source in merged.values()}, {1})
        self.assertEqual({source.get('source_sha256') for source in merged.values()},
                         {row[0].source_sha256 for row in chunks})


class LocalAsyncSession:
    """Run production SQL and transactions against an in-memory SQLite DB."""

    def __init__(self, session):
        self.session = session

    async def scalars(self, statement):
        return self.session.scalars(statement)

    async def execute(self, statement):
        return self.session.execute(statement)

    def add(self, value):
        self.session.add(value)

    def add_all(self, values):
        self.session.add_all(values)

    async def flush(self):
        self.session.flush()

    async def commit(self):
        self.session.commit()

    async def rollback(self):
        self.session.rollback()


class PlanDraftIntegrityTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_engine("sqlite+pysqlite:///:memory:")
        self.addCleanup(self.engine.dispose)
        with self.engine.begin() as connection:
            # Only the storage DDL is adapted; production SELECT/INSERT and
            # the real service/repository transaction behavior are exercised.
            connection.exec_driver_sql("""
                CREATE TABLE products (
                    id BIGINT PRIMARY KEY, name VARCHAR(200) NOT NULL,
                    clause_name VARCHAR(300) NOT NULL, category VARCHAR(50) NOT NULL,
                    insurer VARCHAR(120) NOT NULL, image_url TEXT, description TEXT,
                    min_premium NUMERIC(14,2), max_premium NUMERIC(14,2),
                    target_group VARCHAR(300), highlights JSON, status VARCHAR(30) NOT NULL,
                    active_clause_revision_id CHAR(32),
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
                )
            """)
            connection.exec_driver_sql("""
                CREATE TABLE insurance_plans (
                    id CHAR(32) PRIMARY KEY, user_id BIGINT NOT NULL,
                    plan_name VARCHAR(120) NOT NULL, summary TEXT,
                    insured_profile JSON NOT NULL DEFAULT '{}',
                    annual_premium_budget NUMERIC(14,2), status VARCHAR(30) NOT NULL,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
                )
            """)
            connection.exec_driver_sql("""
                CREATE TABLE insurance_plan_items (
                    id CHAR(32) PRIMARY KEY, plan_id CHAR(32) NOT NULL,
                    product_id BIGINT NOT NULL, priority INTEGER NOT NULL,
                    recommendation_reason TEXT, annual_premium_budget NUMERIC(14,2),
                    status VARCHAR(30) NOT NULL,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
                )
            """)
            connection.execute(text("""
                INSERT INTO products (id,name,clause_name,category,insurer,status)
                VALUES (:id,:name,:clause,:category,'测试保险公司',:status)
            """), [
                {"id": 1, "name": "权威医疗险", "clause": "medical.pdf",
                 "category": "medical", "status": "active"},
                {"id": 2, "name": "权威意外险", "clause": "accident.pdf",
                 "category": "accident", "status": "active"},
                {"id": 3, "name": "已下架产品", "clause": "old.pdf",
                 "category": "life", "status": "inactive"},
            ])
        self.session = LocalAsyncSession(Session(self.engine, expire_on_commit=False))
        self.addCleanup(self.session.session.close)
        self.service = InsurancePlanService(self.session)

    def payload(self, **item_overrides):
        return {
            "plan_name": "医疗保障方案",
            "items": [{
                "product_id": 1, "product_name": "权威医疗险", "category": "medical",
                "annual_premium_budget": "120.50", **item_overrides,
            }],
        }

    async def draft(self, payload):
        @asynccontextmanager
        async def session_factory():
            yield self.session

        runtime = ToolRuntime(
            state={}, context=InsuranceAgentContext(user_id=7), config={},
            stream_writer=lambda _: None, tool_call_id="save-draft", store=None,
        )
        with patch("app.agents.tools.AsyncSessionFactory", session_factory):
            return await save_insurance_plan.ainvoke({
                "type": "tool_call", "name": save_insurance_plan.name, "id": "save-draft",
                "args": {"plan": payload, "runtime": runtime},
            })

    def row_counts(self):
        return tuple(self.session.session.execute(text(
            f"SELECT count(*) FROM {table}"
        )).scalar_one() for table in ("insurance_plans", "insurance_plan_items"))

    async def test_draft_uses_authoritative_product_name_and_category_without_writing(self):
        command = await self.draft(self.payload(product_name="模型错配名称", category="life"))
        item = command.update["pending_plan"]["items"][0]
        self.assertEqual(item["product_name"], "权威医疗险")
        self.assertEqual(item["category"], "medical")
        self.assertEqual(item["annual_premium_budget"], "120.50")
        self.assertEqual(self.row_counts(), (0, 0))

    async def test_each_draft_gets_server_generated_identity_ignoring_model_input(self):
        payload = {**self.payload(), "_draft_id": "a" * 32}
        first = (await self.draft(payload)).update["pending_plan"]
        second = (await self.draft(payload)).update["pending_plan"]
        self.assertRegex(str(first.get("_draft_id")), r"^[0-9a-f]{32}$")
        self.assertRegex(str(second.get("_draft_id")), r"^[0-9a-f]{32}$")
        self.assertNotEqual(first["_draft_id"], "a" * 32)
        self.assertNotEqual(first["_draft_id"], second["_draft_id"])
        self.assertEqual(self.row_counts(), (0, 0))

    async def test_invalid_product_never_becomes_a_confirmable_draft(self):
        for product_id in (3, 999):
            with self.subTest(product_id=product_id):
                result = await self.draft(self.payload(product_id=product_id))
                self.assertIsInstance(result, ToolMessage)
                self.assertEqual(result.status, "error")
        self.assertEqual(self.row_counts(), (0, 0))

    async def test_saving_mismatched_metadata_is_rejected_before_any_business_write(self):
        data = InsurancePlanCreate.model_validate(self.payload(product_name="错误名称"))
        with self.assertRaises(InvalidPlanProductsError):
            await self.service.create_plan(user_id=7, data=data)
        self.assertEqual(self.row_counts(), (0, 0))

    async def test_product_rename_after_confirmation_requires_a_new_draft(self):
        draft = (await self.draft(self.payload())).update["pending_plan"]
        self.session.session.execute(text("UPDATE products SET name='更新后的医疗险' WHERE id=1"))
        self.session.session.commit()
        self.session.session.expire_all()
        with self.assertRaises(InvalidPlanProductsError):
            await self.service.create_plan(user_id=7, data=InsurancePlanCreate.model_validate(draft))
        self.assertEqual(self.row_counts(), (0, 0))

    async def test_product_category_change_after_confirmation_requires_a_new_draft(self):
        draft = (await self.draft(self.payload())).update["pending_plan"]
        self.session.session.execute(text("UPDATE products SET category='life' WHERE id=1"))
        self.session.session.commit()
        self.session.session.expire_all()
        with self.assertRaises(InvalidPlanProductsError):
            await self.service.create_plan(user_id=7, data=InsurancePlanCreate.model_validate(draft))
        self.assertEqual(self.row_counts(), (0, 0))


if __name__ == "__main__":
    unittest.main()
