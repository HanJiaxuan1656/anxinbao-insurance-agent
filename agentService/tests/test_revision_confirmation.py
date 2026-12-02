"""Exercise real approval guards across the display-to-save boundary."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from langgraph.types import Command

from app.agents import orchestrator
from collaboration_fixtures import install_current_evidence_store, reviewed_state


class RevisionConfirmationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = install_current_evidence_store(self)
        self.state = reviewed_state({
            "_draft_id": "a" * 32, "plan_name": "reviewed plan",
            "items": [{"product_id": 1, "product_name": "medical", "category": "medical"}],
        })
        self.runtime = SimpleNamespace(context=SimpleNamespace(user_id=7))
        self.service = SimpleNamespace(create_plan=AsyncMock(return_value=uuid4()))
        self.session = object()

    async def confirm(self, *, replace_in_interrupt=False):
        @asynccontextmanager
        async def sessions():
            yield self.session

        def approve(_):
            if replace_in_interrupt:
                # Keep the historical parent and exact text, but publish another
                # complete revision before the save transaction begins.
                self.store.active_revisions[1] = uuid4()
            return {"action": "approve", "draft_id": "a" * 32}

        with (patch.object(orchestrator, "interrupt", side_effect=approve),
              patch.object(orchestrator, "AsyncSessionFactory", sessions),
              patch.object(orchestrator, "InsurancePlanService", return_value=self.service)):
            return await orchestrator.confirm_plan_node(self.state, self.runtime)

    async def test_revision_published_after_resume_check_blocks_the_actual_save(self):
        result = await self.confirm(replace_in_interrupt=True)
        self.service.create_plan.assert_not_awaited()
        self.assertIsInstance(result, Command)
        self.assertEqual(result.goto, "recommendation_plan")
        self.assertIsNone(result.update["pending_plan"])

    async def test_successful_save_revalidates_with_locks_in_the_service_session(self):
        result = await self.confirm()
        self.service.create_plan.assert_awaited_once()
        locked_checks = [query for query in self.store.queries if query["lock_products"]]
        self.assertEqual(len(locked_checks), 1)
        self.assertIs(locked_checks[0]["session"], self.session)
        self.assertIsNone(result["pending_plan"])


if __name__ == "__main__":
    unittest.main()
