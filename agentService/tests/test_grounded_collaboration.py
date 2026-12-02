"""Integration guards for sourced facts, budgets and sealed claim reviews."""
import copy
import unittest
import json
from decimal import Decimal
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain.tools import ToolRuntime

from app.agents.collaboration import (build_user_case, collect_evidence, require_reviewed_plan,
                                      validate_proposal, UserInfoRequiredError)
from app.agents.contracts import EvidenceBundle, PlanProposal, ResearchRequest, ResearchResult, ReviewReport
from app.agents import collaboration_tools
from app.agents import orchestrator
from app.agents.evidence import source_snapshot
from app.agents.schemas import InsuranceAgentContext
from app.modules.insurance_plan.confirmation import StalePlanDecisionError
from tests.collaboration_fixtures import (reviewed_state, grounded_fact_updates, supported_review_report,
                                           install_current_evidence_store, fixture_clause_chunk)


class GroundedConfirmationTests(unittest.TestCase):
    def state(self):
        return reviewed_state({
            'plan_name': '医疗保障参考', '_draft_id': 'grounded-draft',
            'insured_profile': {'age': 30},
            'items': [{'product_id': 1, 'product_name': '医疗险', 'category': 'medical',
                       'annual_premium_budget': '1000.00'}],
        }, [HumanMessage('给我推荐医疗险，年预算3000元')])

    def test_changing_review_report_after_pass_invalidates_confirmation(self):
        state = self.state()
        require_reviewed_plan(state)
        changed = copy.deepcopy(state)
        changed['review_report']['summary'] = '未经原复核生成的另一份结论'
        with self.assertRaises(StalePlanDecisionError):
            require_reviewed_plan(changed)

    def case_and_proposal(self, allocation='1000.00'):
        state = self.state()
        quote = '我30岁，年预算3000元。'
        request = ResearchRequest(requirements=quote, insured_subject_id='self',
            fact_updates=grounded_fact_updates(quote, '3000') + [dict(
                subject_id='self', subject_label='我', field='age', value='30', source_quote=quote)])
        case = build_user_case({'messages': [HumanMessage(quote)]}, request)
        evidence = EvidenceBundle.model_validate(state['evidence_bundle']).model_copy(update={'case_version': case.version})
        proposal = PlanProposal.model_validate(state['plan_proposal']).model_copy(update={'case_version': case.version})
        proposal.plan.items[0].annual_premium_budget = Decimal(allocation) if allocation is not None else None
        # Revalidate test data through the same public plan schema.
        proposal = PlanProposal.model_validate(proposal.model_dump(mode='json'))
        return case, evidence, proposal

    def test_confirmed_annual_budget_overrun_is_rejected_deterministically(self):
        case, evidence, proposal = self.case_and_proposal('3500.00')
        with self.assertRaisesRegex(ValueError, '超过用户已确认上限3000'):
            validate_proposal(case, evidence, proposal)

    def test_missing_allocation_cannot_hide_budget_overrun(self):
        case, evidence, proposal = self.case_and_proposal(None)
        with self.assertRaisesRegex(ValueError, '每个产品'):
            validate_proposal(case, evidence, proposal)

    def test_confirmed_age_and_subject_cannot_be_replaced_by_plan(self):
        case, evidence, proposal = self.case_and_proposal()
        proposal.plan.insured_profile['age'] = 20
        with self.assertRaisesRegex(ValueError, '年龄'):
            validate_proposal(case, evidence, proposal)
        proposal.plan.insured_profile['age'] = 30
        proposal.plan.insured_profile['subject_id'] = 'mother'
        with self.assertRaisesRegex(ValueError, '被保险人'):
            validate_proposal(case, evidence, proposal)

    def test_unresolved_fact_conflict_requires_user_before_review(self):
        case, evidence, proposal = self.case_and_proposal()
        quote = '我年预算改为2000元。'
        request = case.request.model_copy(update={'fact_updates': [dict(subject_id='self', subject_label='我',
            field='annual_budget', value='2000', source_quote=quote)]})
        changed = build_user_case({'messages': [HumanMessage(case.user_messages[0]), HumanMessage(quote)],
                                  'case_facts': case.facts.model_dump(mode='json')}, request)
        evidence.case_version = changed.version
        proposal.case_version = changed.version
        with self.assertRaises(UserInfoRequiredError):
            validate_proposal(changed, evidence, proposal)

    def test_omitted_new_budget_cannot_silently_use_old_fact(self):
        case, evidence, proposal = self.case_and_proposal('2500.00')
        request = case.request.model_copy(update={'fact_updates': []})
        changed = build_user_case({'messages': [HumanMessage(case.user_messages[0]),
                                               HumanMessage('我年预算改为2000元。')],
                                  'case_facts': case.facts.model_dump(mode='json')}, request)
        evidence.case_version = changed.version
        proposal.case_version = changed.version
        with self.assertRaisesRegex(ValueError, '预算'):
            validate_proposal(changed, evidence, proposal)

    def test_reused_clause_still_requires_actual_current_candidate_query(self):
        case, evidence, _ = self.case_and_proposal()
        research = evidence.result
        with self.assertRaisesRegex(ValueError, '候选产品'):
            collect_evidence(case, research, [], verified_sources=evidence.sources)

    def test_replayed_or_wrong_named_tool_result_cannot_add_evidence(self):
        case, evidence, _ = self.case_and_proposal()
        data = json.dumps(evidence.sources, ensure_ascii=False)
        calls = AIMessage('', tool_calls=[
            {'name': 'query_candidate_products', 'args': {}, 'id': 'products'},
            {'name': 'query_product_clause', 'args': {'product_id': 1}, 'id': 'clause'}])
        products = ToolMessage(json.dumps(evidence.products), name='query_candidate_products', tool_call_id='products')
        wrong = ToolMessage(data, name='wrong_tool', tool_call_id='clause')
        replay = ToolMessage(data, name='query_product_clause', tool_call_id='clause')
        with self.assertRaises(ValueError):
            collect_evidence(case, evidence.result, [calls, products, wrong, replay])

    def test_failed_candidate_call_cannot_be_replayed_as_success(self):
        case, evidence, _ = self.case_and_proposal()
        messages = [AIMessage('', tool_calls=[
            {'name': 'query_candidate_products', 'args': {}, 'id': 'products'},
            {'name': 'query_product_clause', 'args': {'product_id': 1}, 'id': 'clause'}]),
            ToolMessage('查询失败', name='query_candidate_products', tool_call_id='products', status='error'),
            ToolMessage(json.dumps(evidence.products), name='query_candidate_products', tool_call_id='products'),
            ToolMessage(json.dumps(evidence.sources), name='query_product_clause', tool_call_id='clause')]
        with self.assertRaisesRegex(ValueError, '候选产品'):
            collect_evidence(case, evidence.result, messages)


class GroundedToolIntegrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.clauses = install_current_evidence_store(self)

    def state(self):
        return GroundedConfirmationTests().state()

    async def test_recomputed_identity_cannot_authorize_a_forged_pdf_page_in_storage(self):
        for field, value in (('page_number', 2), ('source_sha256', 'f' * 64)):
            with self.subTest(field=field):
                state = self.state()
                original = next(iter(state['evidence_bundle']['sources'].values()))
                row = self.clauses.rows[original['chunk_id']]
                setattr(row, field, value)
                forged = source_snapshot(row)
                with self.assertRaises(ValueError):
                    await orchestrator.verify_current_evidence_sources({'ref-forged': forged})

    async def submit(self, state, reviewer):
        researcher = SimpleNamespace(ainvoke=AsyncMock())
        _, submit = collaboration_tools.create_collaboration_tools(researcher, reviewer)
        @asynccontextmanager
        async def sessions():
            yield object()
        async def normalize(plan):
            return plan
        runtime = ToolRuntime(state=state, context=InsuranceAgentContext(user_id=7), config={},
                              stream_writer=lambda _: None, tool_call_id='submit', store=None)
        with (patch.object(collaboration_tools, 'AsyncSessionFactory', sessions),
              patch.object(collaboration_tools, 'InsurancePlanService', return_value=SimpleNamespace(prepare_draft=normalize))):
            output = await submit.coroutine(PlanProposal.model_validate(state['plan_proposal']), runtime)
        state.update({key: value for key, value in output.update.items() if key != 'messages'})
        return output

    async def test_empty_pass_cannot_create_confirmation_card(self):
        state = self.state()
        reviewer = SimpleNamespace(ainvoke=AsyncMock(return_value={
            'structured_response': ReviewReport(decision='PASS', summary='只有一句通过')}))
        await self.submit(state, reviewer)
        self.assertIsNone(state['pending_plan'])
        self.assertIsNone(state['review_approval'])
        self.assertEqual(state['review_report']['decision'], 'RETURN')

    async def test_reviewer_real_retrieval_joins_sealed_evidence(self):
        state = self.state()
        old_version = state['evidence_bundle']['evidence_version']
        report = supported_review_report({'evidence': state['evidence_bundle'], 'proposal': state['plan_proposal']})
        source = dict(next(iter(state['evidence_bundle']['sources'].values())))
        report.claim_checks[0].source_ids.append('ref-independent')
        messages = [AIMessage('', tool_calls=[{'name': 'query_product_clause', 'args': {'product_id': 1}, 'id': 'read'}]),
                    ToolMessage(json.dumps({'ref-independent': source}), name='query_product_clause', tool_call_id='read')]
        reviewer = SimpleNamespace(ainvoke=AsyncMock(return_value={'structured_response': report, 'messages': messages}))
        await self.submit(state, reviewer)
        self.assertIn('ref-independent', state['evidence_bundle']['sources'])
        self.assertNotEqual(old_version, state['evidence_bundle']['evidence_version'])
        self.assertEqual(state['plan_proposal']['evidence_version'], state['evidence_bundle']['evidence_version'])
        require_reviewed_plan(state)

    async def test_forged_reviewer_citation_fails_closed(self):
        state = self.state()
        report = supported_review_report({'evidence': state['evidence_bundle'], 'proposal': state['plan_proposal']})
        report.claim_checks[0].source_ids = ['ref-forged']
        reviewer = SimpleNamespace(ainvoke=AsyncMock(return_value={'structured_response': report}))
        await self.submit(state, reviewer)
        self.assertIsNone(state['pending_plan'])
        self.assertIsNone(state['review_approval'])

    async def test_verified_reuse_still_runs_fresh_candidates_and_returns_current_evidence(self):
        state = self.state()
        source = source_snapshot(fixture_clause_chunk(product_id=1, clause_name='条款.pdf',
                                                      section_path=['等待期'], content='等待期90天。'))
        request = ResearchRequest.model_validate(state['user_case']['request']).model_copy(
            update={'reuse_verified_sources': True, 'product_ids': [1]})
        finding = dict(product_id=1, statement='等待期90天。', source_ids=['ref-cache'],
                       quotes=[dict(source_id='ref-cache', quote='等待期90天。')])
        researcher = SimpleNamespace(ainvoke=AsyncMock(return_value={
            'structured_response': ResearchResult(status='ready', summary='按本轮事实重筛候选并使用重验原文', findings=[finding]),
            'messages': [AIMessage('', tool_calls=[{'name': 'query_candidate_products', 'args': {}, 'id': 'fresh'}]),
                         ToolMessage(json.dumps(state['evidence_bundle']['products']), name='query_candidate_products', tool_call_id='fresh')]}))
        research, _ = collaboration_tools.create_collaboration_tools(researcher, SimpleNamespace(ainvoke=AsyncMock()))
        runtime = ToolRuntime(state=state, context=InsuranceAgentContext(user_id=7), config={},
                              stream_writer=lambda _: None, tool_call_id='research', store=None)
        state['source_cache'] = {'ref-cache': source}
        output = await research.coroutine(request, runtime)
        payload = json.loads(output.update['messages'][0].text)
        self.assertEqual(payload['status'], 'ready')
        self.assertTrue(output.update['evidence_bundle']['sources']['ref-cache']['reused'])
        self.assertIsNone(output.update['review_approval'])
        self.assertIsNone(output.update['pending_plan'])
        self.assertTrue(any(source['chunk_id'] in query['ids'] for query in self.clauses.queries))
        task = json.loads(researcher.ainvoke.call_args.args[0]['messages'][0].text)
        self.assertEqual(task['verified_sources']['ref-cache']['content_hash'], source['content_hash'])

    async def test_changed_source_blocks_old_confirmation_on_resume(self):
        from langgraph.checkpoint.memory import InMemorySaver
        from langgraph.graph import START, END, StateGraph
        from langgraph.types import Command
        from app.agents.schemas import InsuranceAgentState
        state = self.state()
        builder = StateGraph(InsuranceAgentState, context_schema=InsuranceAgentContext)
        builder.add_node('confirm_plan', orchestrator.confirm_plan_node)
        builder.add_edge(START, 'confirm_plan')
        builder.add_edge('confirm_plan', END)
        graph = builder.compile(checkpointer=InMemorySaver())
        config = {'configurable': {'thread_id': 'source-changed-after-card'}}
        context = InsuranceAgentContext(user_id=7)
        save = AsyncMock()
        with patch.object(orchestrator, 'InsurancePlanService', return_value=SimpleNamespace(create_plan=save)):
            await graph.ainvoke(state, config, context=context)
            snapshot = await graph.aget_state(config)
            self.assertEqual(len(snapshot.interrupts), 1)
            fixture_clause_chunk(product_id=1, clause_name='fixture-1.pdf',
                                 section_path=['测试保障条款'], content='已发布的新修订，等待期30天。')
            await graph.ainvoke(Command(resume={'action': 'approve', 'draft_id': state['pending_plan']['_draft_id']}),
                                config, context=context)
        after = await graph.aget_state(config)
        self.assertIsNone(after.values['pending_plan'])
        self.assertEqual(save.await_count, 0)
        self.assertEqual(len(self.clauses.queries), 2)

    async def test_fact_ledger_reaches_temporary_model_input_without_rewriting_history(self):
        from langchain.agents import create_agent
        from langgraph.checkpoint.memory import InMemorySaver
        from app.agents.middleware import InsuranceAdvisorState
        from app.agents.context_window import limit_advisor_context
        from tests.test_model_context import RecordingModel
        state = self.state()
        original = copy.deepcopy(state['case_facts'])
        model = RecordingModel(responses=[AIMessage('请确认需求。')])
        agent = create_agent(model=model, system_prompt='测试顾问', state_schema=InsuranceAdvisorState,
                             middleware=[limit_advisor_context], checkpointer=InMemorySaver())
        config = {'configurable': {'thread_id': 'facts-temporary-model-input'}}
        await agent.ainvoke({'messages': state['messages'], 'case_facts': original}, config)
        snapshot = await agent.aget_state(config)
        self.assertIn(original['records'][0]['fact_id'], model.seen_messages[0][0].text)
        self.assertEqual(snapshot.values['case_facts'], original)
        self.assertEqual([m.text for m in snapshot.values['messages'][:-1]], [m.text for m in state['messages']])


if __name__ == '__main__':
    unittest.main()
