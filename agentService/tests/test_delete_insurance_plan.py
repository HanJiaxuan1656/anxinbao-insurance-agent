"""Offline deletion regressions using real SQL and SQLite FK transactions."""

import asyncio
import json
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from langchain.tools import ToolRuntime
from pydantic import ValidationError
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session

from app.agents.schemas import InsuranceAgentContext
from app.agents.tools import delete_insurance_plan
from app.modules.insurance_plan.exceptions import InsurancePlanNotDeletableError
from app.modules.insurance_plan.models import InsurancePlanItem
from app.modules.insurance_plan.schemas import (
    InsurancePlanDelete, InsurancePlanDeleteResult,
)
from app.modules.insurance_plan.service import InsurancePlanService
from app.modules.order.models import Order


class AsyncSessionFacade:
    """Run the production repository's statements in a real local SQL transaction."""

    def __init__(self, session):
        self.session = session
        self.fail_commit = False
        self.commit_calls = 0
        self.rollback_calls = 0

    async def execute(self, statement):
        return self.session.execute(statement)

    async def scalars(self, statement):
        return self.session.scalars(statement)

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

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        self.session.close()


class DeleteSchemaTests(unittest.TestCase):
    def test_scope_must_be_explicit_and_exclusive(self):
        for payload in (
            {},
            {"all_plans": False},
            {"plan_id": None},
            {"plan_id": str(uuid4()), "all_plans": True},
        ):
            with self.subTest(payload=payload), self.assertRaises(ValidationError):
                InsurancePlanDelete.model_validate(payload)

    def test_valid_scope_and_uuid_validation(self):
        plan_id = uuid4()
        single = InsurancePlanDelete(plan_id=str(plan_id))
        self.assertEqual(single.plan_id, plan_id)
        self.assertFalse(single.all_plans)
        all_owned = InsurancePlanDelete(all_plans=True)
        self.assertIsNone(all_owned.plan_id)
        for payload in (
            {"plan_id": "not-a-uuid"},
            {"plan_id": 123},
        ):
            with self.subTest(payload=payload), self.assertRaises(ValidationError):
                InsurancePlanDelete.model_validate(payload)

    def test_removed_target_is_rejected_even_with_valid_scope(self):
        for payload in (
            {"target": "profile", "all_plans": True},
            {"target": "profile", "plan_id": str(uuid4())},
            {"target": "plan", "all_plans": True},
        ):
            with self.subTest(payload=payload), self.assertRaises(ValidationError):
                InsurancePlanDelete.model_validate(payload)
        schema = InsurancePlanDelete.model_json_schema()
        self.assertEqual(set(schema["properties"]), {"plan_id", "all_plans"})
        self.assertFalse(schema["additionalProperties"])

    def test_result_count_is_derived_from_affected_ids(self):
        for ids in ([], [uuid4(), uuid4()]):
            result = InsurancePlanDeleteResult(affected_plan_ids=ids)
            self.assertEqual(result.affected_count, len(ids))
            self.assertEqual(result.protected_count, 0)
            self.assertEqual(result.model_dump()["affected_count"], len(ids))
            self.assertNotIn("target", result.model_dump())


class DeletePersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_engine("sqlite+pysqlite:///:memory:")

        @event.listens_for(self.engine, "connect")
        def enable_cascade(connection, _):
            connection.execute("PRAGMA foreign_keys=ON")

        self.owned_a, self.owned_b, self.empty_owned, self.foreign = [
            uuid4() for _ in range(4)
        ]
        self.owner = 11
        self.other_user = 22
        self.item_ids = [uuid4() for _ in range(4)]
        with self.engine.begin() as connection:
            # Handwritten DDL replaces only PostgreSQL-specific JSONB syntax.
            # Production SQLAlchemy expressions, UUID/JSON binds, RETURNING,
            # transaction commit/rollback and FK cascade run without mocks.
            connection.exec_driver_sql("""
                CREATE TABLE insurance_plans (
                    id CHAR(32) PRIMARY KEY, user_id BIGINT NOT NULL,
                    plan_name VARCHAR(120) NOT NULL, summary TEXT,
                    insured_profile JSON NOT NULL DEFAULT '{}',
                    annual_premium_budget NUMERIC(14,2),
                    status VARCHAR(30) NOT NULL,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
                )
            """)
            connection.exec_driver_sql("""
                CREATE TABLE insurance_plan_items (
                    id CHAR(32) PRIMARY KEY, plan_id CHAR(32) NOT NULL
                        REFERENCES insurance_plans(id) ON DELETE CASCADE,
                    product_id BIGINT NOT NULL, priority INTEGER NOT NULL,
                    recommendation_reason TEXT, annual_premium_budget NUMERIC(14,2),
                    status VARCHAR(30) NOT NULL,
                    created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
                    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL
                )
            """)
            Order.__table__.create(connection)
            profiles = [{"age": 30, "health": {"smoker": False}}, {"age": 31}, {}, {"age": 55}]
            plans = [self.owned_a, self.owned_b, self.empty_owned, self.foreign]
            for index, (plan_id, profile) in enumerate(zip(plans, profiles)):
                connection.execute(text("""
                    INSERT INTO insurance_plans
                        (id,user_id,plan_name,summary,insured_profile,annual_premium_budget,status)
                    VALUES (:id,:user_id,:name,:summary,:profile,:budget,:status)
                """), {
                    "id": plan_id.hex,
                    "user_id": self.owner if index < 3 else self.other_user,
                    "name": f"plan-{index}", "summary": f"summary-{index}",
                    "profile": json.dumps(profile), "budget": 150.25 + index,
                    "status": "insured" if index == 0 else "uninsured",
                })
                connection.execute(text("""
                    INSERT INTO insurance_plan_items
                        (id,plan_id,product_id,priority,recommendation_reason,annual_premium_budget,status)
                    VALUES (:id,:plan_id,:product,:priority,:reason,:budget,:status)
                """), {
                    "id": self.item_ids[index].hex, "plan_id": plan_id.hex,
                    "product": index + 1, "priority": index + 1,
                    "reason": f"reason-{index}", "budget": 150.25 + index,
                    "status": "insured" if index == 0 else "uninsured",
                })
        self.session = AsyncSessionFacade(Session(self.engine, expire_on_commit=False))
        self.service = InsurancePlanService(self.session)
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.session.session.close)

    def snapshot(self):
        with self.engine.connect() as connection:
            plans = {
                row["id"]: dict(row)
                for row in connection.execute(
                    text("SELECT * FROM insurance_plans ORDER BY id")
                ).mappings()
            }
            items = {
                row["id"]: dict(row)
                for row in connection.execute(
                    text("SELECT * FROM insurance_plan_items ORDER BY id")
                ).mappings()
            }
        return plans, items

    async def delete(self, **scope):
        return await self.service.delete_plan(
            self.owner, InsurancePlanDelete(**scope)
        )

    async def test_single_plan_delete_cascades_only_its_items_and_is_repeatable(self):
        before_plans, before_items = self.snapshot()
        result = await self.delete(plan_id=self.owned_b)
        self.assertEqual(result.affected_plan_ids, [self.owned_b])
        self.assertEqual(result.protected_plan_ids, [])
        after_plans, after_items = self.snapshot()
        self.assertEqual(after_plans, {k: v for k, v in before_plans.items() if k != self.owned_b.hex})
        self.assertEqual(after_items, {k: v for k, v in before_items.items() if v["plan_id"] != self.owned_b.hex})
        self.assertEqual((await self.delete(plan_id=self.owned_b)).affected_count, 0)
        fk = next(iter(InsurancePlanItem.__table__.c.plan_id.foreign_keys))
        self.assertEqual(fk.ondelete, "CASCADE")

    async def test_single_insured_or_applying_plan_delete_is_rejected(self):
        # 1. 已投保方案禁止删除
        before = self.snapshot()
        with self.assertRaises(InsurancePlanNotDeletableError):
            await self.delete(plan_id=self.owned_a)
        self.assertEqual(self.snapshot(), before)

        # 2. 投保中（含主状态为 applying，或主状态虽为 uninsured 但明细含非 uninsured）同样禁止删除
        with self.engine.begin() as connection:
            connection.execute(
                text("UPDATE insurance_plan_items SET status = 'insured' WHERE plan_id = :pid"),
                {"pid": self.owned_b.hex},
            )
        before_applying = self.snapshot()
        with self.assertRaises(InsurancePlanNotDeletableError):
            await self.delete(plan_id=self.owned_b)
        self.assertEqual(self.snapshot(), before_applying)

    async def test_all_plans_delete_protects_insured_and_never_affects_other_user(self):
        before_plans, before_items = self.snapshot()
        result = await self.delete(all_plans=True)
        self.assertEqual(set(result.affected_plan_ids), {self.owned_b, self.empty_owned})
        self.assertEqual(result.affected_count, 2)
        self.assertEqual(result.protected_plan_ids, [self.owned_a])
        self.assertEqual(result.protected_count, 1)
        after_plans, after_items = self.snapshot()
        self.assertEqual(
            after_plans,
            {
                self.owned_a.hex: before_plans[self.owned_a.hex],
                self.foreign.hex: before_plans[self.foreign.hex],
            },
        )
        self.assertEqual(
            after_items,
            {
                k: v for k, v in before_items.items()
                if v["plan_id"] in {self.owned_a.hex, self.foreign.hex}
            },
        )
        second = await self.delete(all_plans=True)
        self.assertEqual(second.affected_count, 0)
        self.assertEqual(second.protected_plan_ids, [self.owned_a])

    async def test_foreign_or_unknown_plan_id_is_noop(self):
        before = self.snapshot()
        for plan_id in (self.foreign, uuid4()):
            with self.subTest(plan_id=plan_id):
                result = await self.delete(plan_id=plan_id)
                self.assertEqual(result.affected_plan_ids, [])
                self.assertEqual(result.affected_count, 0)
                self.assertEqual(self.snapshot(), before)

    async def test_cancelled_deletion_restores_plans_and_cascaded_items(self):
        before = self.snapshot()
        for single in (True, False):
            with patch.object(self.session, "commit", side_effect=asyncio.CancelledError):
                with self.assertRaises(asyncio.CancelledError):
                    if single:
                        await self.service.delete_plan_by_id(self.owner, self.owned_b)
                    else:
                        await self.delete(all_plans=True)
            self.assertFalse(self.session.session.in_transaction())
            self.assertEqual(self.snapshot(), before)

    async def test_commit_failure_restores_plans_and_cascaded_items(self):
        before = self.snapshot()
        self.session.fail_commit = True
        with self.assertRaisesRegex(RuntimeError, "injected commit failure"):
            await self.delete(all_plans=True)
        self.assertEqual(self.session.rollback_calls, 1)
        self.assertEqual(self.snapshot(), before)

    async def test_tool_blocks_single_insured_plan_and_reports_protected_on_all_plans(self):
        runtime = ToolRuntime(
            state={}, context=InsuranceAgentContext(user_id=self.owner), config={},
            stream_writer=lambda _: None, tool_call_id="delete-plan", store=None,
        )
        before = self.snapshot()
        with patch("app.agents.tools.AsyncSessionFactory", return_value=self.session):
            blocked = await delete_insurance_plan.ainvoke({
                "type": "tool_call", "name": delete_insurance_plan.name,
                "id": "delete-insured", "args": {
                    "request": {"plan_id": str(self.owned_a)},
                    "runtime": runtime,
                },
            })
        self.assertEqual(blocked.status, "success")
        blocked_payload = json.loads(blocked.content)
        self.assertTrue(blocked_payload["blocked"])
        self.assertEqual(blocked_payload["affected_count"], 0)
        self.assertEqual(blocked_payload["protected_plan_ids"], [str(self.owned_a)])
        self.assertIn("不可删除", blocked_payload["message"])
        self.assertEqual(self.snapshot(), before)

        before_plans, before_items = before
        with patch("app.agents.tools.AsyncSessionFactory", return_value=self.session) as factory:
            message = await delete_insurance_plan.ainvoke({
                "type": "tool_call", "name": delete_insurance_plan.name,
                "id": "delete-plan", "args": {
                    "request": {"all_plans": True},
                    "runtime": runtime,
                },
            })
        self.assertEqual(message.status, "success")
        payload = json.loads(message.content)
        self.assertNotIn("target", payload)
        self.assertEqual(set(payload["affected_plan_ids"]), {
            str(self.owned_b), str(self.empty_owned),
        })
        self.assertEqual(payload["affected_count"], 2)
        self.assertEqual(payload["protected_plan_ids"], [str(self.owned_a)])
        self.assertEqual(payload["protected_count"], 1)
        self.assertIn("受保护未删除", payload["message"])
        factory.assert_called_once_with()
        after_plans, after_items = self.snapshot()
        self.assertEqual(
            after_plans,
            {
                self.owned_a.hex: before_plans[self.owned_a.hex],
                self.foreign.hex: before_plans[self.foreign.hex],
            },
        )
        self.assertEqual(
            after_items,
            {
                k: v for k, v in before_items.items()
                if v["plan_id"] in {self.owned_a.hex, self.foreign.hex}
            },
        )


class DeleteToolWiringTests(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_scope_is_correctable_without_opening_a_session(self):
        for request in (
            {},
            {"plan_id": str(uuid4()), "all_plans": True},
        ):
            with self.subTest(request=request):
                with patch("app.agents.tools.AsyncSessionFactory") as factory:
                    result = await delete_insurance_plan.ainvoke({
                        "type": "tool_call", "name": delete_insurance_plan.name,
                        "id": "invalid-delete", "args": {"request": request},
                    })
                self.assertEqual(result.status, "error")
                self.assertIn("修正", result.content)
                factory.assert_not_called()

    async def test_legacy_profile_request_is_rejected_before_opening_session(self):
        runtime = ToolRuntime(
            state={}, context=InsuranceAgentContext(user_id=11), config={},
            stream_writer=lambda _: None, tool_call_id="legacy-profile", store=None,
        )
        for request in (
            {"target": "profile", "all_plans": True},
            {"target": "profile", "plan_id": str(uuid4())},
        ):
            with self.subTest(request=request):
                with patch("app.agents.tools.AsyncSessionFactory") as factory:
                    result = await delete_insurance_plan.ainvoke({
                        "type": "tool_call", "name": delete_insurance_plan.name,
                        "id": "legacy-profile", "args": {
                            "request": request, "runtime": runtime,
                        },
                    })
                self.assertEqual(result.status, "error")
                self.assertIn("target", result.content)
                factory.assert_not_called()

    async def test_model_tool_schema_has_no_target_or_profile_option(self):
        schema = delete_insurance_plan.tool_call_schema.model_json_schema()
        encoded = json.dumps(schema)
        self.assertNotIn('"target"', encoded)
        self.assertNotIn('"profile"', encoded)

    async def test_delete_tool_is_registered_with_insurance_advisor(self):
        from app.agents.insurance_advisor import init_insurance_advisor

        model, agent = object(), object()
        with (
            patch("app.agents.insurance_advisor.build_chat_model", return_value=model),
            patch("app.agents.insurance_advisor.create_agent", return_value=agent) as create,
            patch("app.agents.insurance_advisor.logger"),
        ):
            actual = init_insurance_advisor()
        self.assertIs(actual, agent)
        self.assertIn(delete_insurance_plan, create.call_args.kwargs["tools"])
        self.assertNotIn("delete_insurance_data", [
            tool.name for tool in create.call_args.kwargs["tools"]
        ])
        self.assertIs(create.call_args.kwargs["model"], model)


if __name__ == "__main__":
    unittest.main()
