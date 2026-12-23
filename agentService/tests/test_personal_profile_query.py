"""Offline profile-query regressions executing the real repository SQL in SQLite."""

import json
import unittest
from datetime import datetime
from unittest.mock import patch
from uuid import UUID

from langchain.tools import ToolRuntime
from sqlalchemy import create_engine, event, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from app.agents.schemas import InsuranceAgentContext
from app.agents.tools import find_personal_profile
from app.modules.insurance_plan.repository import InsurancePlanRepository
from app.modules.insurance_plan.schemas import PersonalProfileQueryResult, PersonalProfileRead
from app.modules.insurance_plan.service import InsurancePlanService
from tests.helpers.sqlite_schema import create_sqlite_tables


def jsonb_typeof(value):
    """SQLite transport equivalent of PostgreSQL's JSONB type inspection."""
    if value is None:
        return None
    # SQLite JSON affinity may expose a stored numeric JSON scalar as int/float.
    decoded = value if isinstance(value, (int, float)) else json.loads(value)
    if isinstance(decoded, dict):
        return "object"
    if isinstance(decoded, list):
        return "array"
    if decoded is None:
        return "null"
    if isinstance(decoded, bool):
        return "boolean"
    if isinstance(decoded, str):
        return "string"
    return "number"


class QuerySession:
    def __init__(self, session):
        self.session = session
        self.statements = []

    async def execute(self, statement):
        self.statements.append(statement)
        return self.session.execute(statement)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        self.session.close()


class ProfileSchemaTests(unittest.TestCase):
    def test_has_profile_is_computed_and_serialized_for_empty_result(self):
        result = PersonalProfileQueryResult(profiles=[])
        self.assertFalse(result.has_profile)
        self.assertEqual(result.model_dump(), {"profiles": [], "has_profile": False})

    def test_snapshots_remain_separate_with_their_plan_and_timestamps(self):
        timestamp = datetime(2026, 11, 20, 8, 0)
        rows = [
            PersonalProfileRead(
                plan_id=UUID(int=index), plan_name=f"plan-{index}",
                insured_profile=profile, created_at=timestamp, updated_at=timestamp,
            )
            for index, profile in ((1, {"age": 30}), (2, {"age": 8}))
        ]
        result = PersonalProfileQueryResult(profiles=rows)
        self.assertTrue(result.has_profile)
        self.assertEqual([row.insured_profile for row in result.profiles], [{"age": 30}, {"age": 8}])
        self.assertEqual([row.plan_id for row in result.profiles], [UUID(int=1), UUID(int=2)])
        self.assertTrue(result.model_dump()["has_profile"])


class ProfileQueryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.engine = create_engine("sqlite+pysqlite:///:memory:")

        @event.listens_for(self.engine, "connect")
        def register_jsonb_typeof(connection, _):
            connection.create_function("jsonb_typeof", 1, jsonb_typeof)

        self.owner, self.other_user, self.empty_user = 11, 22, 33
        self.expected_profiles = {
            1: {"age": 30, "health": {"smoker": False}},
            2: {"age": 8, "needs": ["medical", "accident"]},
            3: {"age": 55},
            4: {"age": 31},
        }
        with self.engine.begin() as connection:
            create_sqlite_tables(connection, tables=("users", "insurance_plans"))
            connection.execute(text(
                "INSERT INTO users (id, username, email) VALUES (:u1, 'owner', 'owner@example.com'), (:u2, 'other', 'other@example.com'), (:u3, 'empty', 'empty@example.com')"
            ), {"u1": self.owner, "u2": self.other_user, "u3": self.empty_user})
            fixtures = [
                (1, self.owner, self.expected_profiles[1], "2026-11-19 08:00:00", "2026-11-19 09:00:00"),
                (2, self.owner, self.expected_profiles[2], "2026-11-19 08:00:00", "2026-11-20 09:00:00"),
                (3, self.owner, self.expected_profiles[3], "2026-11-19 08:00:00", "2026-11-20 09:00:00"),
                (4, self.owner, self.expected_profiles[4], "2026-11-18 08:00:00", "2026-11-20 09:00:00"),
                (5, self.other_user, {"age": 99}, "2026-11-21 08:00:00", "2026-11-21 09:00:00"),
                (6, self.owner, {}, "2026-11-21 08:00:00", "2026-11-21 09:00:00"),
                (7, self.empty_user, {}, "2026-11-21 08:00:00", "2026-11-21 09:00:00"),
            ]
            # A JSONB column itself can hold non-object JSON even though new
            # plan schemas require dicts; such rows must never become profiles.
            for index, value in enumerate(([], [{"age": 42}], None, "text", 17, True), start=8):
                fixtures.append((index, self.owner, value, "2026-11-21 08:00:00", "2026-11-21 09:00:00"))
            for index, user_id, profile, created_at, updated_at in reversed(fixtures):
                connection.execute(text("""
                    INSERT INTO insurance_plans
                    (id,user_id,plan_name,insured_profile,created_at,updated_at)
                    VALUES (:id,:user_id,:name,:profile,:created_at,:updated_at)
                """), {
                    "id": UUID(int=index).hex, "user_id": user_id,
                    "name": f"plan-{index}", "profile": json.dumps(profile),
                    "created_at": created_at, "updated_at": updated_at,
                })
        self.session = QuerySession(Session(self.engine))
        self.repository = InsurancePlanRepository(self.session)
        self.service = InsurancePlanService(self.session)
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.session.session.close)

    def snapshot(self):
        return list(self.session.session.execute(text(
            "SELECT * FROM insurance_plans ORDER BY id"
        )).mappings())

    async def test_repository_queries_only_owned_nonempty_dicts_in_one_select(self):
        before = self.snapshot()
        rows = await self.repository.find_profiles(self.owner)
        self.assertEqual({row.plan_id for row in rows}, {UUID(int=index) for index in (1, 2, 3, 4)})
        self.assertEqual(len(self.session.statements), 1)
        self.assertEqual(self.snapshot(), before)
        sql = str(self.session.statements[0].compile(dialect=postgresql.dialect()))
        self.assertIn("insurance_plans.user_id =", sql)
        self.assertIn("jsonb_typeof(insurance_plans.insured_profile) =", sql)
        self.assertIn("insurance_plans.insured_profile !=", sql)
        self.assertNotIn("insurance_plan_items", sql)

    async def test_result_sort_is_updated_then_created_then_stable_id(self):
        result = await self.service.find_personal_profile(self.owner)
        expected = [UUID(int=index) for index in (2, 3, 4, 1)]
        self.assertEqual([row.plan_id for row in result.profiles], expected)
        repeated = await self.service.find_personal_profile(self.owner)
        self.assertEqual([row.plan_id for row in repeated.profiles], expected)

    async def test_service_returns_separate_complete_snapshots_with_source(self):
        result = await self.service.find_personal_profile(self.owner)
        self.assertTrue(result.has_profile)
        self.assertEqual(len(result.profiles), 4)
        for row in result.profiles:
            self.assertEqual(row.insured_profile, self.expected_profiles[row.plan_id.int])
            self.assertEqual(row.plan_name, f"plan-{row.plan_id.int}")
            self.assertIsInstance(row.created_at, datetime)
            self.assertIsInstance(row.updated_at, datetime)

    async def test_no_plans_and_only_empty_profiles_both_report_absence(self):
        for user_id in (self.empty_user, 404):
            with self.subTest(user_id=user_id):
                result = await self.service.find_personal_profile(user_id)
                self.assertEqual(result.profiles, [])
                self.assertEqual(result.model_dump(), {"profiles": [], "has_profile": False})

    async def test_other_user_gets_only_their_own_profile(self):
        result = await self.service.find_personal_profile(self.other_user)
        self.assertEqual([row.plan_id for row in result.profiles], [UUID(int=5)])
        self.assertEqual(result.profiles[0].insured_profile, {"age": 99})

    async def test_tool_uses_runtime_identity_and_returns_json_serializable_snapshots(self):
        runtime = ToolRuntime(
            state={}, context=InsuranceAgentContext(user_id=self.owner), config={},
            stream_writer=lambda _: None, tool_call_id="profile-query", store=None,
        )
        from unittest.mock import Mock
        from app.agents.dependencies import agent_deps_scope

        factory = Mock(return_value=self.session)
        with agent_deps_scope(session_factory=factory):
            message = await find_personal_profile.ainvoke({
                "type": "tool_call", "name": find_personal_profile.name, "id": "profile-query",
                "args": {"runtime": runtime, "user_id": self.other_user},
            })
        self.assertEqual(message.status, "success")
        payload = json.loads(message.content)
        self.assertTrue(payload["has_profile"])
        self.assertEqual([row["plan_id"] for row in payload["profiles"]], [str(UUID(int=index)) for index in (2, 3, 4, 1)])
        self.assertEqual(payload["profiles"][0]["insured_profile"], self.expected_profiles[2])
        self.assertIsInstance(payload["profiles"][0]["updated_at"], str)
        factory.assert_called_once_with()

    async def test_tool_empty_result_is_explicit_and_has_no_model_user_id_field(self):
        runtime = ToolRuntime(
            state={}, context=InsuranceAgentContext(user_id=404), config={},
            stream_writer=lambda _: None, tool_call_id="empty-profile", store=None,
        )
        from app.agents.dependencies import agent_deps_scope

        with agent_deps_scope(session_factory=lambda: self.session):
            payload = await find_personal_profile.ainvoke({"runtime": runtime})
        self.assertEqual(payload, {"profiles": [], "has_profile": False})
        schema = find_personal_profile.tool_call_schema.model_json_schema()
        self.assertNotIn("user_id", schema.get("properties", {}))
        self.assertNotIn("runtime", schema.get("properties", {}))
        self.assertTrue(callable(find_personal_profile.handle_validation_error))


if __name__ == "__main__":
    unittest.main()
