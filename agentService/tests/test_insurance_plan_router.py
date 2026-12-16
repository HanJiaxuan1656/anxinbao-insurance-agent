"""Offline router and persistence tests for insurance plan endpoints."""

import asyncio
from contextlib import asynccontextmanager
from copy import deepcopy
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from langchain.tools import ToolRuntime
from app.agents.tools import update_insurance_plan
from app.agents.schemas import InsuranceAgentContext, InsuranceAgentState
from app.agents.workflows import plan as plan_workflow
from app.core.exceptions import ApplicationError
from app.modules.auth.dependencies import get_current_user_id
from app.modules.insurance_plan.exceptions import (
    InsurancePlanDraftConflictError,
    InsurancePlanNotDeletableError,
    InsurancePlanNotFoundError,
)
from app.modules.insurance_plan.models import InsurancePlanConfirmation
from app.modules.insurance_plan.router import (
    get_insurance_plan_service,
    router,
)
from app.modules.insurance_plan.schemas import InsurancePlanCreate, InsurancePlanDelete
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


class InsurancePlanRouterTests(unittest.IsolatedAsyncioTestCase):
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
        self.draft = InsurancePlanCreate.model_validate({
            "plan_name": "故障恢复测试",
            "items": [{"product_id": 1, "product_name": "医疗险A", "category": "medical"}],
        })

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
            InsurancePlanConfirmation.__table__.create(connection)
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

    @asynccontextmanager
    async def plan_session(self):
        with Session(self.engine, expire_on_commit=False) as session:
            yield AsyncSessionFacade(session)

    async def test_replaying_approval_checkpoint_returns_original_plan_and_items(self):
        builder = StateGraph(InsuranceAgentState, context_schema=InsuranceAgentContext)
        builder.add_node("validate_plan", plan_workflow.validate_plan_node)
        builder.add_node("confirm_plan", plan_workflow.confirm_plan_node)
        builder.add_node("recommendation_plan", lambda state: self.fail("不应重新生成草稿"))
        builder.add_edge(START, "validate_plan")
        builder.add_edge("confirm_plan", END)
        saver = InMemorySaver()
        graph = builder.compile(checkpointer=saver)
        context = InsuranceAgentContext(user_id=self.owner, thread_id=uuid4())
        config = {"configurable": {"thread_id": str(context.thread_id)}}
        draft = self.draft.model_dump(mode="json")
        with patch.object(plan_workflow, "AsyncSessionFactory", self.plan_session):
            await graph.ainvoke({"pending_plan": draft}, config, context=context)
            pending = await graph.aget_state(config)
            draft_id = pending.interrupts[0].value["draft_id"]
            decision = {"action": "approve", "draft_id": draft_id}
            # 只恢复确认前的检查点，保留第一次确认已经提交的业务数据。
            before_approval = deepcopy(saver)
            first = await graph.ainvoke(Command(resume=decision), config, context=context)
            restored = builder.compile(checkpointer=before_approval)
            replay = await restored.ainvoke(Command(resume=decision), config, context=context)

        with self.engine.connect() as connection:
            ids = connection.scalars(text(
                "SELECT id FROM insurance_plans WHERE plan_name = '故障恢复测试'"
            )).all()
            self.assertEqual(len(ids), 1, ids)
            receipt = connection.execute(text(
                "SELECT thread_id, draft_id, user_id, plan_id FROM insurance_plan_confirmations"
            )).one()
            self.assertEqual(tuple(receipt), (context.thread_id.hex, UUID(draft_id).hex, self.owner, ids[0]))
            items = connection.scalars(text(
                "SELECT product_id FROM insurance_plan_items WHERE plan_id = :id"
            ), {"id": ids[0]}).all()
        self.assertEqual(items, [1])
        for result in (first, replay):
            self.assertIn(str(UUID(ids[0])), result["messages"][-1].text)
            self.assertIsNone(result["pending_plan"])
            self.assertIsNone(result["pending_draft_id"])

    async def test_update_tool_requires_confirmation_and_replay_does_not_replace_items_twice(self):
        context = InsuranceAgentContext(user_id=self.owner, thread_id=uuid4())
        runtime = ToolRuntime(state={}, context=context, config={}, stream_writer=lambda _: None,
                              tool_call_id="update", store=None)
        with patch("app.agents.tools.AsyncSessionFactory", self.plan_session):
            command = await update_insurance_plan.ainvoke({
                "type": "tool_call", "name": update_insurance_plan.name, "id": "update",
                "args": {"plan_id": str(self.plan_id), "replacement": self.draft.model_dump(), "runtime": runtime},
            })
        service = InsurancePlanService(self.session)
        builder = StateGraph(InsuranceAgentState, context_schema=InsuranceAgentContext)
        builder.add_node("validate_plan", plan_workflow.validate_plan_node)
        builder.add_node("confirm_plan", plan_workflow.confirm_plan_node)
        builder.add_node("recommendation_plan", lambda state: self.fail("不能退回新建"))
        builder.add_edge(START, "validate_plan")
        builder.add_edge("confirm_plan", END)
        for action in ("discard", "approve"):
            saver = InMemorySaver()
            graph = builder.compile(checkpointer=saver)
            config = {"configurable": {"thread_id": str(context.thread_id)}}
            with patch.object(plan_workflow, "AsyncSessionFactory", self.plan_session):
                await graph.ainvoke(command.update, config, context=context)
                card = (await graph.aget_state(config)).interrupts[0].value
                self.assertEqual(card["change"]["original"]["plan_name"], "家庭基础保障")
                self.assertEqual(card["plan"]["plan_name"], self.draft.plan_name)
                decision = {"action": action, "operation": "update", "draft_id": card["draft_id"]}
                old = deepcopy(saver)
                await graph.ainvoke(Command(resume=decision), config, context=context)
                current = await service.get_plan(self.owner, self.plan_id)
                if action == "discard":
                    self.assertEqual(current.plan_name, "家庭基础保障")
                    self.assertEqual(len(current.items), 2)
                    continue
                self.assertEqual(current.plan_name, self.draft.plan_name)
                self.assertEqual(len(current.items), 1)
                await builder.compile(checkpointer=old).ainvoke(Command(resume=decision), config, context=context)
                self.assertEqual((await service.get_plan(self.owner, self.plan_id)).items, current.items)

    async def test_batch_delete_freezes_targets_and_rechecks_before_commit(self):
        service = InsurancePlanService(self.session)
        change = await service.prepare_change(self.owner, InsurancePlanDelete(all_plans=True))
        later = await service.create_plan(self.owner, self.draft)
        key = (self.owner, uuid4(), uuid4(), change)
        with self.engine.begin() as c:
            c.exec_driver_sql("UPDATE insurance_plan_items SET status='applying'")
        with self.assertRaises(InsurancePlanNotDeletableError):
            await service.confirm_change(*key)
        with self.engine.begin() as c:
            c.exec_driver_sql("UPDATE insurance_plan_items SET status='uninsured'")
        self.assertTrue(await service.confirm_change(*key))
        self.assertFalse(await service.confirm_change(*key))
        self.assertEqual([p.id for p in await service.find_plan(self.owner)], [later])
        self.assertEqual([p.id for p in await service.find_plan(self.other_user)], [self.other_plan_id])

    async def test_update_failure_rolls_back_and_stale_delete_cannot_remove_new_version(self):
        service = InsurancePlanService(self.session)
        scope = InsurancePlanDelete(plan_id=self.plan_id)
        deletion = await service.prepare_change(self.owner, scope)
        change = await service.prepare_change(self.owner, scope, self.draft)
        key = (self.owner, uuid4(), uuid4(), change)
        self.session.fail_commit = True
        with self.assertRaisesRegex(RuntimeError, "injected commit failure"):
            await service.confirm_change(*key)
        self.session.fail_commit = False
        self.assertEqual(len((await service.get_plan(self.owner, self.plan_id)).items), 2)
        self.assertTrue(await service.confirm_change(*key))
        with self.assertRaises(InsurancePlanNotDeletableError):
            await service.confirm_change(self.owner, uuid4(), uuid4(), deletion)
        self.assertEqual((await service.get_plan(self.owner, self.plan_id)).plan_name, self.draft.plan_name)

    async def test_confirmation_key_scopes_by_thread_and_draft_and_checks_owner(self):
        save = InsurancePlanService(self.session).create_or_get_plan_from_draft
        thread_id, draft_id = uuid4(), uuid4()
        key = {"thread_id": thread_id, "draft_id": draft_id}
        first = await save(user_id=self.owner, **key, data=self.draft)
        other_draft = await save(
            user_id=self.owner, thread_id=thread_id, draft_id=uuid4(), data=self.draft
        )
        other_thread = await save(
            user_id=self.owner, thread_id=uuid4(), draft_id=draft_id, data=self.draft
        )
        self.assertEqual(len({first, other_draft, other_thread}), 3)
        with self.assertRaises(InsurancePlanDraftConflictError) as conflict:
            await save(user_id=self.other_user, **key, data=self.draft)
        self.assertEqual(conflict.exception.status_code, 409)
        self.assertEqual(await save(user_id=self.owner, **key, data=self.draft), first)

    async def test_replay_returns_original_id_after_product_delisting(self):
        service = InsurancePlanService(self.session)
        request = dict(user_id=self.owner, thread_id=uuid4(), draft_id=uuid4(), data=self.draft)
        plan_id = await service.create_or_get_plan_from_draft(**request)
        with self.engine.begin() as connection:
            connection.exec_driver_sql("UPDATE products SET status = 'inactive' WHERE id = 1")
        self.assertEqual(await service.create_or_get_plan_from_draft(**request), plan_id)

    async def test_replay_does_not_recreate_deleted_plan(self):
        service = InsurancePlanService(self.session)
        request = dict(user_id=self.owner, thread_id=uuid4(), draft_id=uuid4(), data=self.draft)
        plan_id = await service.create_or_get_plan_from_draft(**request)
        await service.delete_plan_by_id(self.owner, plan_id)
        with self.assertRaises(InsurancePlanNotFoundError):
            await service.create_or_get_plan_from_draft(**request)
        self.assertEqual([p.id for p in await service.find_plan(self.owner)], [self.plan_id])

    async def test_interrupted_direct_plan_creation_rolls_back(self):
        service = InsurancePlanService(self.session)
        with patch.object(self.session, "commit", side_effect=asyncio.CancelledError):
            with self.assertRaises(asyncio.CancelledError):
                await service.create_plan(self.owner, self.draft)
        self.assertFalse(self.session.session.in_transaction())
        self.assertEqual([p.id for p in await service.find_plan(self.owner)], [self.plan_id])

    async def test_failed_commit_does_not_consume_confirmation_key(self):
        save = InsurancePlanService(self.session).create_or_get_plan_from_draft
        request = dict(user_id=self.owner, thread_id=uuid4(), draft_id=uuid4(), data=self.draft)
        self.session.fail_commit = True
        with self.assertRaisesRegex(RuntimeError, "injected commit failure"):
            await save(**request)
        self.session.fail_commit = False
        saved = await save(**request)
        self.assertEqual(await save(**request), saved)
        with self.engine.connect() as connection:
            ids = connection.scalars(text(
                "SELECT id FROM insurance_plans WHERE plan_name = '故障恢复测试'"
            )).all()
        self.assertEqual(ids, [saved.hex])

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
        for status in ("applying", "insured"):
            with self.subTest(status=status):
                self.session.session.execute(
                    text("UPDATE insurance_plans SET status=:status WHERE id=:id"),
                    {"status": status, "id": self.plan_id.hex},
                )
                self.session.session.commit()
                response = self.client.delete(f"/api/v1/insurance-plans/{self.plan_id}")
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.json()["code"], "INSURANCE_PLAN_NOT_DELETABLE")
                plan = self.client.get(f"/api/v1/insurance-plans/{self.plan_id}").json()
                self.assertEqual(plan["status"], status)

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

    def test_direct_insured_endpoint_is_removed_and_does_not_change_plan(self):
        url = f"/api/v1/insurance-plans/{self.plan_id}"
        response = self.client.patch(f"{url}/items/{self.item_1}/insured")
        self.assertEqual(response.status_code, 404)
        plan = self.client.get(url).json()
        self.assertEqual(plan["status"], "uninsured")
        self.assertEqual([item["status"] for item in plan["items"]], ["uninsured", "uninsured"])
        self.assertEqual(self.session.session.scalar(text("SELECT count(*) FROM orders")), 0)
        self.assertEqual(self.session.session.scalar(text("SELECT count(*) FROM policies")), 0)


if __name__ == "__main__":
    unittest.main()
