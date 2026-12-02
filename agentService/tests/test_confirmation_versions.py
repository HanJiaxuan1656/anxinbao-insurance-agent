"""Offline regressions for stale, replayed and legacy plan confirmations."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph

from app.agents import orchestrator
from app.agents.schemas import InsuranceAgentContext, InsuranceAgentState
from app.core.exceptions import ApplicationError
from app.modules.chat.router import get_chat_service, router
from app.modules.chat.schemas import ChatRequest
from app.modules.chat.service import ChatService
from test_chat_regressions import MemoryOperations, Sessions
from collaboration_fixtures import reviewed_state, install_current_evidence_store


CURRENT_DRAFT = "a" * 32
OLD_DRAFT = "b" * 32


def checkpoint(draft_id=CURRENT_DRAFT, *, interrupted=True, nested=False):
    plan = {"plan_name": "current", "items": [{
        "product_id": 1, "product_name": "medical plan", "category": "medical",
    }]}
    if draft_id is not None:
        plan["_draft_id"] = draft_id
    interrupt = SimpleNamespace(value={"draft_id": draft_id, "plan": plan})
    return SimpleNamespace(
        values=(reviewed_state(plan) if draft_id is not None else {"messages": [], "pending_plan": plan}),
        interrupts=(interrupt,) if interrupted and not nested else (),
        tasks=(SimpleNamespace(interrupts=(interrupt,)),) if interrupted and nested else (),
    )


class ConfirmationVersionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.operations = MemoryOperations()
        self.sessions = Sessions()
        self.agent = SimpleNamespace(
            aget_state=AsyncMock(return_value=checkpoint()),
            astream=Mock(side_effect=AssertionError("unexpected model execution")),
        )
        patcher = patch("app.modules.chat.service.thread_operation", self.operations.operation)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.thread_id = uuid4()

    async def prepare(self, decision):
        service = ChatService(self.agent, self.sessions)
        self.addAsyncCleanup(service.aclose)
        return await service.prepare_chat(7, ChatRequest(
            thread_id=self.thread_id, decision=decision,
        ))

    async def assert_conflict(self, decision):
        service = ChatService(self.agent, self.sessions)
        try:
            with self.assertRaises(ApplicationError) as raised:
                await service.prepare_chat(7, ChatRequest(
                    thread_id=self.thread_id, decision=decision,
                ))
        finally:
            await service.aclose()
        self.assertEqual(raised.exception.status_code, 409)
        self.assertEqual(raised.exception.code, "STALE_PLAN_DECISION")
        self.assertFalse(self.operations.held)
        self.assertEqual(self.sessions.updates, [])
        self.assertEqual(self.agent.astream.call_count, 0)

    async def test_old_tab_cannot_approve_reject_or_discard_current_draft(self):
        for action in ("approve", "reject", "discard"):
            with self.subTest(action=action):
                await self.assert_conflict({
                    "action": action, "draft_id": OLD_DRAFT,
                    "reject_reason": "change budget",
                })

    async def test_missing_draft_identity_cannot_resume_current_interrupt(self):
        await self.assert_conflict({"action": "approve"})

    async def test_consumed_confirmation_cannot_be_replayed(self):
        self.agent.aget_state.return_value = checkpoint(interrupted=False)
        await self.assert_conflict({"action": "approve", "draft_id": CURRENT_DRAFT})

    async def test_legacy_checkpoint_without_identity_requires_new_draft(self):
        self.agent.aget_state.return_value = checkpoint(draft_id=None)
        await self.assert_conflict({"action": "approve", "draft_id": CURRENT_DRAFT})

    async def test_interrupt_must_describe_the_current_state_draft(self):
        snapshot = checkpoint()
        snapshot.interrupts[0].value["draft_id"] = OLD_DRAFT
        self.agent.aget_state.return_value = snapshot
        await self.assert_conflict({"action": "approve", "draft_id": CURRENT_DRAFT})

    async def test_matching_current_confirmation_can_be_prepared(self):
        await self.prepare({"action": "approve", "draft_id": CURRENT_DRAFT})
        self.assertIn(self.thread_id, self.operations.held)
        self.assertEqual(self.agent.astream.call_count, 0)

    async def test_matching_nested_interrupt_is_supported(self):
        self.agent.aget_state.return_value = checkpoint(nested=True)
        await self.prepare({"action": "discard", "draft_id": CURRENT_DRAFT})
        self.assertIn(self.thread_id, self.operations.held)

    async def test_checkpoint_failure_is_not_misreported_as_stale_draft(self):
        self.agent.aget_state.side_effect = RuntimeError("checkpoint unavailable")
        with self.assertRaisesRegex(RuntimeError, "checkpoint unavailable"):
            await self.prepare({"action": "approve", "draft_id": CURRENT_DRAFT})
        self.assertFalse(self.operations.held)
        self.assertEqual(self.agent.astream.call_count, 0)

    async def test_ownership_is_checked_before_reading_checkpoint(self):
        self.sessions.exists = False
        with self.assertRaises(ApplicationError) as raised:
            await self.prepare({"action": "approve", "draft_id": CURRENT_DRAFT})
        self.assertEqual(raised.exception.status_code, 404)
        self.assertEqual(self.agent.aget_state.call_count, 0)
        self.assertFalse(self.operations.held)


class ConfirmationHttpTests(unittest.TestCase):
    def test_stale_confirmation_returns_json_409_before_sse_starts(self):
        agent = SimpleNamespace(
            aget_state=AsyncMock(return_value=checkpoint()),
            astream=Mock(side_effect=AssertionError("unexpected model execution")),
        )
        sessions, operations = Sessions(), MemoryOperations()
        app = FastAPI()
        app.include_router(router)

        @app.exception_handler(ApplicationError)
        async def application_error(request, error):
            return JSONResponse(status_code=error.status_code, content={
                "code": error.code, "message": error.message,
            })

        async def service_dependency():
            service = ChatService(agent, sessions)
            try:
                yield service
            finally:
                await service.aclose()

        app.dependency_overrides[get_chat_service] = service_dependency
        with (
            patch("app.modules.chat.service.thread_operation", operations.operation),
            patch("app.modules.chat.service.logger"),
        ):
            with TestClient(app) as client:
                response = client.post(
                    "/api/v1/chat", headers={"x-user-id": "7"},
                    json={"thread_id": str(uuid4()), "decision": {
                        "action": "approve", "draft_id": OLD_DRAFT,
                    }},
                )
        self.assertEqual(response.status_code, 409)
        self.assertIn("application/json", response.headers["content-type"])
        self.assertEqual(response.json()["code"], "STALE_PLAN_DECISION")
        self.assertEqual(agent.astream.call_count, 0)
        self.assertFalse(operations.held)


class ConfirmationNodeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.clauses = install_current_evidence_store(self)
        self.plan = {
            "_draft_id": CURRENT_DRAFT,
            "plan_name": "current",
            "items": [{
                "product_id": 1, "product_name": "medical plan", "category": "medical",
            }],
        }
        self.runtime = SimpleNamespace(context=SimpleNamespace(user_id=7))

    async def test_interrupt_exposes_the_persisted_draft_identity(self):
        with patch.object(orchestrator, "interrupt", return_value={
            "action": "discard", "draft_id": CURRENT_DRAFT,
        }) as pause:
            result = await orchestrator.confirm_plan_node(reviewed_state(self.plan), self.runtime)
        self.assertEqual(pause.call_args.args[0].get("draft_id"), CURRENT_DRAFT)
        self.assertIsNone(result["pending_plan"])

    async def test_node_rejects_stale_decisions_before_any_write(self):
        @asynccontextmanager
        async def session_factory():
            yield object()

        service = SimpleNamespace(create_plan=AsyncMock(return_value="saved-plan"))
        for action in ("approve", "reject", "discard"):
            with self.subTest(action=action):
                with (
                    patch.object(orchestrator, "interrupt", return_value={
                        "action": action, "draft_id": OLD_DRAFT, "reject_reason": "change budget",
                    }),
                    patch.object(orchestrator, "AsyncSessionFactory", session_factory),
                    patch.object(orchestrator, "InsurancePlanService", return_value=service),
                ):
                    with self.assertRaises(ApplicationError) as raised:
                        await orchestrator.confirm_plan_node(reviewed_state(self.plan), self.runtime)
                self.assertEqual(raised.exception.status_code, 409)
                self.assertEqual(self.plan["_draft_id"], CURRENT_DRAFT)
        self.assertEqual(service.create_plan.call_count, 0)


class ConfirmationGraphTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.clauses = install_current_evidence_store(self)

    async def test_real_checkpoint_rejects_old_tab_and_completed_replay(self):
        builder = StateGraph(InsuranceAgentState, context_schema=InsuranceAgentContext)
        builder.add_node("confirm_plan", orchestrator.confirm_plan_node)
        builder.add_edge(START, "confirm_plan")
        builder.add_edge("confirm_plan", END)
        graph = builder.compile(checkpointer=InMemorySaver())
        thread_id = uuid4()
        config = {"configurable": {"thread_id": str(thread_id)}}
        context = InsuranceAgentContext(user_id=7)
        saved = []

        class PlanService:
            async def create_plan(self, *, user_id, data):
                saved.append((user_id, data))
                return "saved-plan"

        @asynccontextmanager
        async def session_factory():
            yield object()

        def draft(draft_id, name):
            return {
                "_draft_id": draft_id, "plan_name": name,
                "items": [{"product_id": 1, "product_name": "medical plan", "category": "medical"}],
            }

        for draft_id, name in ((OLD_DRAFT, "old plan"), (CURRENT_DRAFT, "current plan")):
            await graph.ainvoke(reviewed_state(draft(draft_id, name)), config, context=context)
        snapshot = await graph.aget_state(config)
        self.assertEqual(snapshot.interrupts[0].value["draft_id"], CURRENT_DRAFT)

        operations, sessions = MemoryOperations(), Sessions()
        with (
            patch("app.modules.chat.service.thread_operation", operations.operation),
            patch.object(orchestrator, "AsyncSessionFactory", session_factory),
            patch.object(orchestrator, "InsurancePlanService", return_value=PlanService()),
        ):
            stale = ChatService(graph, sessions)
            with self.assertRaises(ApplicationError):
                await stale.prepare_chat(7, ChatRequest(
                    thread_id=thread_id, decision={"action": "approve", "draft_id": OLD_DRAFT},
                ))
            self.assertEqual(saved, [])
            current = ChatService(graph, sessions)
            events = await current.prepare_chat(7, ChatRequest(
                thread_id=thread_id, decision={"action": "approve", "draft_id": CURRENT_DRAFT},
            ))
            result = [event async for event in events]
            await current.aclose()
            self.assertEqual(result[-1].event, "done")
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0][0], 7)
            self.assertEqual(saved[0][1].plan_name, "current plan")
            replay = ChatService(graph, sessions)
            with self.assertRaises(ApplicationError):
                await replay.prepare_chat(7, ChatRequest(
                    thread_id=thread_id, decision={"action": "approve", "draft_id": CURRENT_DRAFT},
                ))
            self.assertEqual(len(saved), 1)
            self.assertFalse(operations.held)
