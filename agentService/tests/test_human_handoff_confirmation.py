"""Handoff approval, stale decisions and checkpoint replay regressions."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID, uuid4

from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.agents import orchestrator
from app.agents.schemas import InsuranceAgentContext, InsuranceAgentState
from app.common.models import Base
from app.core.exceptions import ApplicationError
from app.modules.chat.schemas import ChatRequest
from app.modules.chat.service import ChatService
from app.modules.human_ticket.models import HumanHandoffTicket
from test_chat_regressions import MemoryOperations, Sessions
from test_human_ticket_service import AsyncSessionFacade


CURRENT = "a" * 32
OLD = "b" * 32
KIND = "human_handoff_confirmation"


def decision(action="approve", draft_id=CURRENT, **extra):
    return {"type": KIND, "action": action, "draft_id": draft_id, **extra}


def draft():
    return {"_draft_id": CURRENT, "category": "投诉", "reason": "需要人工协助",
            "contact_phone": "13812345678", "policy_no": "POL-2026-0001"}


def snapshot(*, handoff=True, nested=False):
    data = draft() if handoff else {"_draft_id": CURRENT, "plan_name": "plan", "items": []}
    value = {"type": KIND, "draft_id": CURRENT, "ticket": data} if handoff else {"draft_id": CURRENT, "plan": data}
    item = SimpleNamespace(value=value)
    return SimpleNamespace(
        values={"messages": [], "pending_handoff": data if handoff else None,
                "pending_plan": None if handoff else data},
        interrupts=() if nested else (item,),
        tasks=(SimpleNamespace(interrupts=(item,)),) if nested else (),
    )


class HandoffConfirmationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.engine = create_engine("sqlite+pysqlite:///:memory:")
        Base.metadata.create_all(self.engine, tables=[HumanHandoffTicket.__table__])
        self.session = AsyncSessionFacade(Session(self.engine, expire_on_commit=False))
        self.addCleanup(self.engine.dispose)
        self.addCleanup(self.session.session.close)
        self.thread_id = uuid4()
        self.config = {"configurable": {"thread_id": str(self.thread_id)}}
        self.runtime = SimpleNamespace(context=InsuranceAgentContext(user_id=7))

    @asynccontextmanager
    async def session_factory(self):
        yield self.session

    async def test_approval_is_replay_idempotent_and_returns_masked_ticket(self):
        events = []
        with (
            patch.object(orchestrator, "interrupt", return_value=decision()),
            patch.object(orchestrator, "AsyncSessionFactory", self.session_factory),
            patch.object(orchestrator, "emit_additional_info", side_effect=events.append),
        ):
            first = await orchestrator.confirm_handoff_node({"pending_handoff": draft()}, self.runtime, self.config)
            second = await orchestrator.confirm_handoff_node({"pending_handoff": draft()}, self.runtime, self.config)
        rows = self.session.session.query(HumanHandoffTicket).all()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].user_id, 7)
        self.assertEqual(rows[0].thread_id, self.thread_id)
        self.assertEqual(rows[0].draft_id, UUID(CURRENT))
        self.assertEqual(rows[0].contact_phone, "13812345678")
        self.assertIsNone(first["pending_handoff"])
        self.assertIsNone(second["pending_handoff"])
        self.assertEqual(events[0]["handoff_ticket"]["id"], events[1]["handoff_ticket"]["id"])
        self.assertEqual(events[0]["handoff_ticket"]["contact_phone"], "138****5678")
        self.assertIn(str(rows[0].id), first["messages"][0].content)

    async def test_interrupt_exposes_type_draft_masked_preview_and_actions(self):
        with patch.object(orchestrator, "interrupt", return_value=decision("discard")) as pause:
            result = await orchestrator.confirm_handoff_node({"pending_handoff": draft()}, self.runtime, self.config)
        payload = pause.call_args.args[0]
        self.assertEqual(payload["type"], KIND)
        self.assertEqual(payload["draft_id"], CURRENT)
        self.assertEqual(payload["actions"], ["approve", "reject", "discard"])
        self.assertTrue(payload["confirm_info"])
        self.assertEqual(payload["ticket"]["contact_phone"], "138****5678")
        self.assertIsNone(result["pending_handoff"])
        self.assertEqual(self.session.session.query(HumanHandoffTicket).count(), 0)

    async def test_reject_returns_to_collection_and_clears_draft(self):
        with patch.object(orchestrator, "interrupt", return_value=decision("reject", feedback="改为理赔咨询")):
            result = await orchestrator.confirm_handoff_node({"pending_handoff": draft()}, self.runtime, self.config)
        self.assertEqual(result.goto, "human_handoff")
        self.assertIsNone(result.update["pending_handoff"])
        self.assertEqual(self.session.session.query(HumanHandoffTicket).count(), 0)

    async def test_stale_legacy_and_cross_type_decisions_fail_before_write(self):
        from app.modules.human_ticket.confirmation import require_matching_handoff_draft

        for pending, incoming in (
            (draft(), decision(draft_id=OLD)), (None, decision()),
            ({"reason": "legacy"}, decision()), (draft(), {"action": "approve", "draft_id": CURRENT}),
            (draft(), decision("invalid")), (draft(), decision(type="plan_confirmation")),
        ):
            with self.subTest(pending=pending, incoming=incoming):
                with self.assertRaises(ApplicationError) as raised:
                    require_matching_handoff_draft(pending, incoming)
                self.assertEqual(raised.exception.status_code, 409)
        with patch.object(orchestrator, "interrupt", return_value=decision(draft_id=OLD)):
            with self.assertRaises(ApplicationError):
                await orchestrator.confirm_handoff_node({"pending_handoff": draft()}, self.runtime, self.config)
        self.assertEqual(self.session.session.query(HumanHandoffTicket).count(), 0)

    async def test_real_checkpoint_approval_persists_ticket_card_and_rejects_replay(self):
        builder = StateGraph(InsuranceAgentState, context_schema=InsuranceAgentContext)
        builder.add_node("confirm_handoff", orchestrator.confirm_handoff_node)
        builder.add_edge(START, "confirm_handoff")
        builder.add_edge("confirm_handoff", END)
        graph = builder.compile(checkpointer=InMemorySaver())
        await graph.ainvoke({"messages": [], "pending_handoff": draft()},
            self.config, context=self.runtime.context)
        self.assertEqual(self.session.session.query(HumanHandoffTicket).count(), 0)
        operations, sessions = MemoryOperations(), Sessions()
        with (
            patch("app.modules.chat.service.thread_operation", operations.operation),
            patch.object(orchestrator, "AsyncSessionFactory", self.session_factory),
        ):
            service = ChatService(graph, sessions)
            events = await service.prepare_chat(7, ChatRequest(thread_id=self.thread_id, decision=decision()))
            result = [event async for event in events]
            await service.aclose()
            self.assertEqual(result[-1].event, "done")
            card = next(event.data["handoff_ticket"] for event in result if event.event == "additional_info")
            self.assertEqual(card["thread_id"], str(self.thread_id))
            self.assertEqual(card["status"], "open")
            saved = await graph.aget_state(self.config)
            self.assertFalse(saved.interrupts)
            self.assertIsNone(saved.values["pending_handoff"])
            self.assertIn("确认提交人工服务工单", saved.values["messages"][0].content)
            final_id = saved.values["messages"][-1].id
            self.assertEqual(saved.values["additional_info"][final_id]["handoff_ticket"]["id"], card["id"])
            replay = ChatService(graph, sessions)
            with self.assertRaises(ApplicationError) as raised:
                await replay.prepare_chat(7, ChatRequest(thread_id=self.thread_id, decision=decision()))
            await replay.aclose()
            self.assertEqual(raised.exception.status_code, 409)
        self.assertEqual(self.session.session.query(HumanHandoffTicket).count(), 1)
        self.assertFalse(operations.held)

    async def test_reject_feedback_reaches_collection_as_latest_human_message(self):
        collected = []

        async def collect(state):
            collected.append(state["messages"][-1])
            return {}

        builder = StateGraph(InsuranceAgentState, context_schema=InsuranceAgentContext)
        builder.add_node("confirm_handoff", orchestrator.confirm_handoff_node)
        builder.add_node("human_handoff", collect)
        builder.add_edge(START, "confirm_handoff")
        builder.add_edge("confirm_handoff", END)
        builder.add_edge("human_handoff", END)
        graph = builder.compile(checkpointer=InMemorySaver())
        await graph.ainvoke({"messages": [], "pending_handoff": draft()}, self.config, context=self.runtime.context)
        operations = MemoryOperations()
        with patch("app.modules.chat.service.thread_operation", operations.operation):
            service = ChatService(graph, Sessions())
            events = await service.prepare_chat(7, ChatRequest(
                thread_id=self.thread_id, decision=decision("reject", feedback="改为理赔咨询"),
            ))
            result = [event async for event in events]
            await service.aclose()
        self.assertEqual(result[-1].event, "done")
        self.assertEqual(len(collected), 1)
        self.assertEqual(collected[0].type, "human")
        self.assertIn("改为理赔咨询", collected[0].content)
        self.assertEqual(self.session.session.query(HumanHandoffTicket).count(), 0)


class HandoffPrevalidationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.operations = MemoryOperations()
        self.sessions = Sessions()
        self.agent = SimpleNamespace(aget_state=AsyncMock(return_value=snapshot()),
            astream=Mock(side_effect=AssertionError("must validate before streaming")))
        patcher = patch("app.modules.chat.service.thread_operation", self.operations.operation)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.thread_id = uuid4()

    async def prepare(self, incoming):
        service = ChatService(self.agent, self.sessions)
        self.addAsyncCleanup(service.aclose)
        return await service.prepare_chat(7, ChatRequest(thread_id=self.thread_id, decision=incoming))

    async def test_current_handoff_and_nested_interrupt_are_accepted(self):
        for nested in (False, True):
            self.agent.aget_state.return_value = snapshot(nested=nested)
            service = ChatService(self.agent, self.sessions)
            try:
                await service.prepare_chat(7, ChatRequest(
                    thread_id=self.thread_id, decision=decision("discard"),
                ))
            finally:
                await service.aclose()

    async def test_plan_and_handoff_cannot_resume_each_other_even_with_matching_id(self):
        for handoff, incoming in (
            (True, {"action": "approve", "draft_id": CURRENT}),
            (False, decision()),
        ):
            current = snapshot(handoff=handoff)
            current.values["pending_handoff"] = draft()
            current.values["pending_plan"] = {"_draft_id": CURRENT, "plan_name": "plan", "items": []}
            self.agent.aget_state.return_value = current
            with self.assertRaises(ApplicationError) as raised:
                await self.prepare(incoming)
            self.assertEqual(raised.exception.status_code, 409)
            self.assertFalse(self.operations.held)

    async def test_missing_stale_and_consumed_handoff_confirmations_are_rejected(self):
        for mutation in ("stale", "consumed", "wrong_interrupt_type", "wrong_interrupt_id"):
            current = snapshot()
            incoming = decision(draft_id=OLD) if mutation == "stale" else decision()
            if mutation == "consumed":
                current.interrupts = ()
            elif mutation == "wrong_interrupt_type":
                current.interrupts[0].value.pop("type")
            elif mutation == "wrong_interrupt_id":
                current.interrupts[0].value["draft_id"] = OLD
            self.agent.aget_state.return_value = current
            with self.subTest(mutation=mutation), self.assertRaises(ApplicationError):
                await self.prepare(incoming)
            self.assertFalse(self.operations.held)

    async def test_reject_accepts_feedback_and_existing_plan_reason(self):
        for field in ("feedback", "reject_reason"):
            request = ChatRequest(thread_id=self.thread_id, decision=decision("reject", **{field: "更改原因"}))
            self.assertEqual(request.decision[field], "更改原因")
        with self.assertRaises(ValueError):
            ChatRequest(thread_id=self.thread_id, decision=decision("reject", feedback=" "))
