"""Run all three real agent graphs through chat, repair, and confirmation offline."""

import json
import re
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from pydantic import Field

from app.agents import collaboration_tools, insurance_advisor, middleware, orchestrator, specialists, tools
from app.agents.collaboration import require_reviewed_plan
from app.agents.contracts import ResearchResult, ReviewReport
from app.agents.schemas import InsuranceAgentContext, InsuranceAgentState
from app.core.config import settings
from app.core.exceptions import ApplicationError
from app.modules.chat import service as chat_service
from app.modules.chat.schemas import ChatRequest
from app.modules.chat_thread.service import ChatThreadService
from app.modules.insurance_plan.schemas import InsurancePlanCreate
from test_chat_regressions import MemoryOperations, Sessions
from tests.collaboration_fixtures import grounded_fact_updates, install_current_evidence_store, fixture_clause_chunk


RESEARCH_PRIVATE = "research-private-transcript-marker"
REVIEW_PRIVATE = "review-private-transcript-marker"
RAW_CLAUSE = "等待期90天；实际投保与承保条件以保险公司核保为准。"


def call(name, args, call_id):
    return {"name": name, "args": args, "id": call_id}


class RoleModel(FakeMessagesListChatModel):
    """Deterministic models; LangChain still runs their actual tool graphs."""

    role: str
    seen_messages: list[list[BaseMessage]] = Field(default_factory=list)
    seen_tags: list[list[str]] = Field(default_factory=list)
    bound_names: list[list[str]] = Field(default_factory=list)
    case_facts: dict = Field(default_factory=dict)
    review_task: dict = Field(default_factory=dict)

    def bind_tools(self, tools, **kwargs):
        self.bound_names.append([tool.name for tool in tools])
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        self.seen_messages.append(list(messages))
        self.seen_tags.append(list(run_manager.tags) if run_manager else [])
        last = messages[-1]
        index = len(self.seen_messages)
        if self.role == "planner":
            answer = self._plan(messages, last, index)
        elif self.role == "researcher":
            answer = self._research(last, index)
        else:
            answer = self._review(last, index)
        return ChatResult(generations=[ChatGeneration(message=answer)])

    def _plan(self, messages, last, index):
        if isinstance(last, ToolMessage) and last.name == "research_products":
            data = json.loads(last.text)
            if data.get("status") != "ready":
                raise AssertionError(f"research did not complete: {data}")
            evidence = data["evidence_bundle"]
            self.case_facts = data['case_facts']
            product = evidence["products"][0]
            claims = [finding for finding in evidence['result']['findings']
                      if finding['product_id'] == product['id']]
            source_ids = list(dict.fromkeys(ref for finding in claims for ref in finding['source_ids']))
            proposal = {
                "case_version": data["case_version"],
                "evidence_version": evidence["evidence_version"],
                "plan": {"plan_name": "医疗保障参考方案", "insured_profile": {"age": 30},
                         "items": [{"product_id": product["id"],
                                    "product_name": "规划者临时名称", "category": "medical",
                                    "annual_premium_budget": "1000.00",
                                    "recommendation_reason": f"等待期90天。[{source_ids[0]}]预算分配仅供参考。"}]},
                "evidence_refs": [{"product_id": product["id"], "source_ids": source_ids,
                                   'claim_ids': [finding['claim_id'] for finding in claims]}],
            }
            return AIMessage("", tool_calls=[call("submit_plan_proposal", {"proposal": proposal}, f"submit-{index}")])
        if isinstance(last, ToolMessage) and last.name == "submit_plan_proposal":
            data = json.loads(last.text)
            if data.get("status") != "PASS":
                raise AssertionError(f"review did not pass: {data}")
            return AIMessage("参考方案已经复核，请查看确认卡。")
        latest_user = next(message.text for message in reversed(messages) if isinstance(message, HumanMessage))
        amount = re.search(r'年预算(?:改为|调整为|为)?(\d+(?:\.\d+)?)元', latest_user)
        if amount is None:
            raise AssertionError(f'test planner requires an explicit yearly user budget: {latest_user}')
        budget = amount.group(1)
        prior_budget = next((record for record in reversed(self.case_facts.get('records', []))
                             if record['subject_id'] == 'self' and record['field'] == 'annual_budget'
                             and record['status'] == 'confirmed'), None)
        if prior_budget is None:
            updates = grounded_fact_updates(latest_user, budget)
        elif prior_budget['value'] != budget:
            updates = [dict(subject_id='self', subject_label='我', field='annual_budget', value=budget,
                            source_quote=latest_user, confirmed=True, supersedes=prior_budget['fact_id'])]
        else:
            updates = []
        request = {"requirements": latest_user, "purpose": "recommendation",
                   "categories": ["medical"], "questions": ["等待期与承保限制是什么？"],
                   'insured_subject_id': 'self', 'fact_updates': updates}
        return AIMessage("", tool_calls=[call("research_products", {"request": request}, f"research-{index}")])

    def _research(self, last, index):
        if isinstance(last, HumanMessage):
            return AIMessage(RESEARCH_PRIVATE, tool_calls=[call(
                "query_candidate_products", {"categories": ["medical"], "limit_per_category": 2},
                f"candidates-{index}",
            )])
        if isinstance(last, ToolMessage) and last.name == "query_candidate_products":
            product = json.loads(last.text)[0]
            return AIMessage(RESEARCH_PRIVATE, tool_calls=[call(
                "query_product_clause", {"query": "等待期与承保限制", "product_id": product["id"]},
                f"clause-{index}",
            )])
        if isinstance(last, ToolMessage) and last.name == "query_product_clause":
            sources = json.loads(last.text)
            ref, source = next(iter(sources.items()))
            payload = {"status": "ready", "summary": "已经查询真实候选和原文。",
                       "findings": [{"product_id": source["product_id"],
                                     "statement": "等待期90天，需以核保为准。", "source_ids": [ref],
                                     'quotes': [{'source_id': ref, 'quote': source['content']}]}]}
            return AIMessage(RESEARCH_PRIVATE, tool_calls=[call(ResearchResult.__name__, payload, f"research-output-{index}")])
        raise AssertionError("researcher received an unexpected task transcript")

    def _review(self, last, index):
        if isinstance(last, HumanMessage):
            task = json.loads(last.text)
            self.review_task = task
            product_id = task["proposal"]["plan"]["items"][0]["product_id"]
            return AIMessage(REVIEW_PRIVATE, tool_calls=[call(
                "query_product_clause", {"query": "独立核实等待期和承保限制", "product_id": product_id},
                f"review-read-{index}",
            )])
        if isinstance(last, ToolMessage) and last.name == "query_product_clause":
            sources = json.loads(last.text)
            selected = {claim_id for ref in self.review_task['proposal']['evidence_refs'] for claim_id in ref['claim_ids']}
            checks = [dict(claim_id=finding['claim_id'], status='supported',
                           source_ids=[ref for ref, source in sources.items()
                                       if source['product_id'] == finding['product_id']],
                           summary='独立查询后逐字核对等待期和承保限制。')
                      for finding in self.review_task['evidence']['result']['findings']
                      if finding['claim_id'] in selected]
            return AIMessage(REVIEW_PRIVATE, tool_calls=[call(
                ReviewReport.__name__, {"decision": "PASS", "summary": "原文与预算参考说明一致。",
                                        'claim_checks': checks},
                f"review-output-{index}",
            )])
        raise AssertionError("reviewer received an unexpected task transcript")


@contextmanager
def generous_local_budgets():
    with patch.object(settings, "llm", SimpleNamespace(
        **{**settings.llm.model_dump(), "advisor_context_tokens": 100_000,
           "context_chars_per_token": 1.0},
    )):
        yield


class RealCollaborationGraphTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.clauses = install_current_evidence_store(self)

    async def test_real_agents_research_review_reject_and_reapprove_one_saved_draft(self):
        from app.rag import retriever

        planner = RoleModel(role="planner", responses=[])
        researcher = RoleModel(role="researcher", responses=[])
        reviewer = RoleModel(role="reviewer", responses=[])
        sessions, operations = Sessions(), MemoryOperations()
        candidates_read, saved = [], []
        product = {"id": 1, "name": "权威医疗险", "category": "medical",
                   "status": "active", "min_premium": 100, "max_premium": None}

        class Products:
            def __init__(self, session):
                pass

            async def list_candidates(self, categories, premium_min, limit_per_category):
                candidates_read.append(list(categories))
                return [dict(product)]

        class Plans:
            def __init__(self, session):
                pass

            async def find_personal_profile(self, user_id):
                return {"profiles": [], "has_profile": False}

            async def prepare_draft(self, plan):
                payload = plan.model_dump()
                payload["items"][0]["product_name"] = product["name"]
                return InsurancePlanCreate.model_validate(payload)

            async def create_plan(self, *, user_id, data):
                saved.append((user_id, data))
                return "saved-real-three-role-draft"

        raw_chunks = [fixture_clause_chunk(product_id=1, clause_name="medical.pdf",
                                           section_path=["等待期"], content=RAW_CLAUSE)]
        retrieve = AsyncMock(return_value=raw_chunks)
        internal_events = []
        original_filter = chat_service.is_internal_message

        def record_filter(message, metadata=None):
            hidden = original_filter(message, metadata)
            if RESEARCH_PRIVATE in message.text or REVIEW_PRIVATE in message.text:
                internal_events.append((hidden, list((metadata or {}).get("tags") or [])))
            return hidden

        with (
            generous_local_budgets(),
            patch.object(insurance_advisor, "build_chat_model", return_value=planner),
            patch.object(specialists, "build_chat_model", side_effect=[researcher, reviewer]),
            patch.object(middleware, "AsyncSessionFactory", sessions),
            patch.object(middleware, "InsurancePlanService", Plans),
            patch.object(tools, "AsyncSessionFactory", sessions),
            patch.object(tools, "ProductService", Products),
            patch.object(collaboration_tools, "AsyncSessionFactory", sessions),
            patch.object(collaboration_tools, "InsurancePlanService", Plans),
            patch.object(orchestrator, "AsyncSessionFactory", sessions),
            patch.object(orchestrator, "InsurancePlanService", Plans),
            patch.object(retriever, "retrieve", retrieve),
            patch.object(chat_service, "thread_operation", operations.operation),
            patch.object(chat_service, "is_internal_message", side_effect=record_filter),
        ):
            advisor = insurance_advisor.init_insurance_advisor()
            builder = StateGraph(InsuranceAgentState, context_schema=InsuranceAgentContext)
            builder.add_node("recommendation_plan", advisor)
            builder.add_node("confirm_plan", orchestrator.confirm_plan_node)
            builder.add_edge(START, "recommendation_plan")
            builder.add_conditional_edges("recommendation_plan", orchestrator.route_after_recommendation)
            builder.add_edge("confirm_plan", END)
            graph = builder.compile(checkpointer=InMemorySaver())
            thread_id = uuid4()
            config = {"configurable": {"thread_id": str(thread_id)}}

            async def send(**kwargs):
                service = chat_service.ChatService(graph, session_factory=sessions)
                try:
                    stream = await service.prepare_chat(7, ChatRequest(thread_id=thread_id, **kwargs))
                    events = [event async for event in stream]
                finally:
                    await service.aclose()
                self.assertFalse(any(event.event == "error" for event in events), [event.data for event in events])
                return events

            async def assert_persisted_confirmation(snapshot, events):
                self.assertEqual([event.data for event in events if event.event == "interrupt"],
                                 [snapshot.interrupts[0].value])
                self.assertEqual(snapshot.interrupts[0].value["draft_id"],
                                 snapshot.values["pending_plan"]["_draft_id"])
                interrupt_id = snapshot.interrupts[0].id
                public = [message for message in snapshot.values["messages"]
                          if isinstance(message, AIMessage) and message.text and not message.tool_calls]
                self.assertTrue(public)
                info = snapshot.values["additional_info"][public[-1].id]
                source_ids = {key for key in info if key.startswith("ref-")}
                streamed_source_ids = {key for event in events if event.event == "additional_info"
                                       and isinstance(event.data, dict) for key in event.data if key.startswith("ref-")}
                self.assertEqual(source_ids, streamed_source_ids)
                self.assertGreaterEqual(len(source_ids), 2, "research and independent review sources both persist")
                for source_id in source_ids:
                    self.assertEqual(info[source_id]["content"], RAW_CLAUSE)
                    self.assertEqual(info[source_id]["product_id"], 1)
                stages = info["workflow_stages"]
                self.assertEqual((stages[0]["stage"], stages[0]["status"]), ("research", "running"))
                self.assertIn(("review", "completed"), [(stage["stage"], stage["status"]) for stage in stages])
                self.assertEqual((stages[-1]["stage"], stages[-1]["status"]), ("awaiting_confirmation", "completed"))
                async with sessions() as session:
                    history = await ChatThreadService(session, graph).get_history(thread_id, 7)
                self.assertEqual(history.messages[-1].additional_info, info)
                self.assertEqual(history.interrupt, snapshot.interrupts[0].value)
                refreshed = await graph.aget_state(config)
                self.assertEqual(refreshed.interrupts[0].id, interrupt_id)

            first_events = await send(message="我30岁，推荐医疗险，年预算3000元。")
            first = await graph.aget_state(config)
            self.assertEqual(len(first.interrupts), 1)
            require_reviewed_plan(first.values)
            await assert_persisted_confirmation(first, first_events)
            self.assertEqual(saved, [])
            first_case = first.values["user_case"]["version"]
            first_evidence = first.values["evidence_bundle"]["evidence_version"]
            first_draft = first.values["pending_plan"]["_draft_id"]

            repaired_events = await send(decision={"action": "reject", "draft_id": first_draft,
                                                   "reject_reason": "年预算改为2000元，请重新研究。"})
            repaired = await graph.aget_state(config)
            self.assertEqual(len(repaired.interrupts), 1)
            require_reviewed_plan(repaired.values)
            await assert_persisted_confirmation(repaired, repaired_events)
            self.assertNotEqual(repaired.values["user_case"]["version"], first_case)
            self.assertNotEqual(repaired.values["evidence_bundle"]["evidence_version"], first_evidence)
            self.assertNotEqual(repaired.values["pending_plan"]["_draft_id"], first_draft)
            self.assertTrue(any("2000" in text for text in repaired.values["user_case"]["user_messages"]))
            budget_records = [record for record in repaired.values['case_facts']['records']
                              if record['field'] == 'annual_budget' and record['subject_id'] == 'self']
            self.assertEqual([(record['value'], record['status']) for record in budget_records],
                             [('3000', 'superseded'), ('2000', 'confirmed')])
            self.assertEqual(budget_records[1]['supersedes'], budget_records[0]['fact_id'])
            self.assertEqual(saved, [])

            approved_id = repaired.values["pending_plan"]["_draft_id"]
            approved_events = await send(decision={"action": "approve", "draft_id": approved_id})
            final = await graph.aget_state(config)
            self.assertEqual(len(saved), 1)
            self.assertEqual(saved[0][0], 7)
            self.assertEqual(saved[0][1].items[0].product_name, product["name"])
            self.assertIsNone(final.values["pending_plan"])
            with self.assertRaises(ApplicationError):
                await send(decision={"action": "approve", "draft_id": approved_id})
            self.assertEqual(len(saved), 1)

        self.assertEqual(len(candidates_read), 2, "each version must execute a real candidate tool call")
        self.assertEqual(retrieve.await_count, 4, "researcher and independent reviewer both read actual clause tools")
        self.assertTrue(internal_events, "observe real nested model events through ChatService")
        self.assertTrue(all(hidden and "insurance_internal" in tags for hidden, tags in internal_events))
        for role in (researcher, reviewer):
            self.assertTrue(all("insurance_internal" in tags for tags in role.seen_tags))
            starts = [messages for messages in role.seen_messages if isinstance(messages[-1], HumanMessage)]
            self.assertEqual(len(starts), 2)
            self.assertTrue(all(len(messages) == 2 for messages in starts), "each invocation starts with only system plus explicit task")
            for messages in starts:
                self.assertNotIn(RESEARCH_PRIVATE, messages[-1].text)
                self.assertNotIn(REVIEW_PRIVATE, messages[-1].text)
        parent_messages = final.values["messages"]
        self.assertFalse(any(message.text in (RESEARCH_PRIVATE, REVIEW_PRIVATE) for message in parent_messages))
        self.assertFalse(any(isinstance(message, ToolMessage) and message.name in {
            "query_candidate_products", "query_product_clause", "ResearchResult", "ReviewReport",
        } for message in parent_messages))
        for source in repaired.values["evidence_bundle"]["sources"].values():
            self.assertEqual(source["content"], RAW_CLAUSE)
            self.assertEqual(source["product_id"], 1)
        review_tasks = [json.loads(messages[-1].text) for messages in reviewer.seen_messages
                        if isinstance(messages[-1], HumanMessage)]
        self.assertEqual(review_tasks[0]["case"]["version"], first_case)
        self.assertEqual(review_tasks[1]["case"]["version"], repaired.values["user_case"]["version"])
        self.assertTrue(any("2000" in text for text in review_tasks[1]["case"]["user_messages"]))
        self.assertEqual(review_tasks[1]["proposal"]["plan"]["items"][0]["product_name"], product["name"])
        reviewed_sources = review_tasks[1]['evidence']['sources']
        merged_sources = repaired.values['evidence_bundle']['sources']
        self.assertLess(len(reviewed_sources), len(merged_sources), 'independent review adds its actual clause read')
        for source_id, source in reviewed_sources.items():
            self.assertEqual(source, merged_sources[source_id])
        public_text = "\n".join(str(event.data) for event in [*first_events, *repaired_events, *approved_events]
                                 if event.event == "message")
        self.assertNotIn(RESEARCH_PRIVATE, public_text)
        self.assertNotIn(REVIEW_PRIVATE, public_text)
        self.assertFalse(operations.held)
        self.assertEqual(sessions.active, 0)


if __name__ == "__main__":
    unittest.main()
