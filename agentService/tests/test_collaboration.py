"""Business handoffs use actual evidence and approval of one immutable draft."""
import unittest
import copy
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from uuid import UUID
from unittest.mock import AsyncMock, patch
from langchain.tools import ToolRuntime
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from app.agents import collaboration as flow
from app.agents.contracts import ResearchRequest, ResearchResult, PlanProposal, ReviewReport
from app.agents import collaboration_tools as tool_flow
from app.agents.schemas import InsuranceAgentContext
from app.modules.insurance_plan.schemas import InsurancePlanCreate
from app.modules.insurance_plan.confirmation import StalePlanDecisionError
from tests.collaboration_fixtures import grounded_fact_updates, supported_review_report, fixture_clause_chunk
from app.agents.evidence import source_snapshot


class CollaborationContractsTests(unittest.TestCase):
    def history(self):
        return [HumanMessage('给父亲买医疗险，年预算3000元'), AIMessage('先核实条款'),
                HumanMessage('增加重疾险', additional_kwargs={'context_internal': True})]

    def test_case_identity_changes_only_when_real_user_facts_change(self):
        request = ResearchRequest(requirements='医疗保障', categories=['medical'])
        first = flow.build_user_case({'messages': self.history()}, request)
        again = flow.build_user_case({'messages': self.history() + [AIMessage('正在查询')]}, request)
        self.assertEqual(first.version, again.version)
        self.assertEqual(first.user_messages, ['给父亲买医疗险，年预算3000元'])
        changed = flow.build_user_case({'messages': self.history() + [HumanMessage('预算改为2000')]}, request)
        self.assertNotEqual(first.version, changed.version)

    def test_research_cannot_invent_sources_or_products(self):
        request = ResearchRequest(requirements='医疗保障', categories=['medical'])
        case = flow.build_user_case({'messages': self.history()}, request)
        result = ResearchResult(status='ready', summary='已研究', findings=[
            {'product_id': 1, 'statement': '等待期90天', 'source_ids': ['ref-1'],
             'quotes': [{'source_id': 'ref-1', 'quote': '等待期90天'}]}])
        with self.assertRaises(ValueError):
            flow.collect_evidence(case, result, [])
        messages = [AIMessage('', tool_calls=[{'name':'query_candidate_products','args':{},'id':'c'},
                                              {'name':'query_product_clause','args':{'product_id':1},'id':'r'}]),
                    ToolMessage('[{"id":1,"name":"医疗险","category":"medical"}]', name='query_candidate_products', tool_call_id='c'),
                    ToolMessage('{"ref-1":{"product_id":2,"content":"等待期90天"}}', name='query_product_clause', tool_call_id='r')]
        with self.assertRaises(ValueError):
            flow.collect_evidence(case, result, messages)

    def test_review_cannot_pass_with_unresolved_issues(self):
        with self.assertRaises(ValueError):
            ReviewReport(decision='PASS', summary='通过', issues=[
                {'code':'unsupported','location':'items[0]','message':'无证据','repair_target':'research'}])

    def test_tool_source_cannot_replace_same_text_from_another_verified_revision(self):
        case = flow.build_user_case({'messages': self.history()},
                                    ResearchRequest(requirements='核对等待期', purpose='question'))
        result = ResearchResult(status='ready', summary='已研究', findings=[
            {'product_id': 1, 'statement': '等待期90天', 'source_ids': ['ref-1'],
             'quotes': [{'source_id': 'ref-1', 'quote': '等待期90天'}]}])
        messages = researched_messages()
        original = json.loads(messages[-1].text)['ref-1']
        cached = dict(original, revision_id=str(UUID(int=909)))
        with self.assertRaises(ValueError):
            flow.collect_evidence(case, result, messages, verified_sources={'ref-1': cached})

    def test_case_gives_specialists_prior_candidate_order_without_old_clause_transcripts(self):
        request=ResearchRequest(requirements='选择第二款',categories=['medical'])
        old=researched_messages()
        old[1]=ToolMessage('[{"id":3,"name":"第一款","category":"medical"},{"id":8,"name":"第二款","category":"medical"}]',
                           name='query_candidate_products',tool_call_id='c')
        history=[HumanMessage('先看看医疗产品'),*old,AIMessage('请选产品'),HumanMessage('用第二款')]
        case=flow.build_user_case({'messages':history},request)
        self.assertEqual([p['id'] for p in case.prior_candidates],[3,8])
        self.assertNotIn('等待期90天',case.model_dump_json())
        after=flow.build_user_case({'messages':history+researched_messages()},request)
        self.assertEqual(case.version,after.version,'current research must not invalidate its own user case')


def researched_messages():
    source = source_snapshot(fixture_clause_chunk(product_id=1, content='等待期90天，具体承保需核保'))
    return [AIMessage('', tool_calls=[
        {'name':'query_candidate_products','args':{'categories':['medical']},'id':'c'},
        {'name':'query_product_clause','args':{'product_id':1},'id':'r'}]),
        ToolMessage('[{"id":1,"name":"权威医疗险","category":"medical"}]', name='query_candidate_products', tool_call_id='c'),
        ToolMessage(json.dumps({'ref-1': source}, ensure_ascii=False), name='query_product_clause', tool_call_id='r')]


class CollaborationToolsTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        fact_quote = '给我推荐医疗险，30岁，年预算3000元'
        self.state = {'messages':[HumanMessage(fact_quote)]}
        self.request = ResearchRequest(requirements='30岁医疗险预算参考3000元', categories=['medical'],
            insured_subject_id='self', fact_updates=grounded_fact_updates(fact_quote))
        self.researcher = SimpleNamespace(ainvoke=AsyncMock(return_value={
            'structured_response': ResearchResult(status='ready',summary='已核实等待期',findings=[
                {'product_id':1,'statement':'等待期90天','source_ids':['ref-1'],
                 'quotes':[{'source_id':'ref-1','quote':'等待期90天'}]}]),
            'messages': researched_messages()}))
        async def review(payload, *args, **kwargs):
            if self.reviewer.ainvoke.return_value is not None:
                return self.reviewer.ainvoke.return_value
            task = json.loads(payload['messages'][0].text)
            return {'structured_response': supported_review_report(task, '证据与约束检查通过')}
        self.reviewer = SimpleNamespace(ainvoke=AsyncMock(side_effect=review, return_value=None))
        self.research, self.submit = tool_flow.create_collaboration_tools(self.researcher,self.reviewer)

    def runtime(self):
        return ToolRuntime(state=self.state,context=InsuranceAgentContext(user_id=7),
            config={},stream_writer=lambda _:None,tool_call_id='task',store=None)

    def apply(self, result):
        self.state.update({key:value for key,value in result.update.items() if key!='messages'})
        self.state['messages'].extend(result.update.get('messages',[]))

    async def research_first(self):
        self.apply(await self.research.coroutine(self.request,self.runtime()))

    def proposal(self):
        return PlanProposal(case_version=self.state['user_case']['version'],
            evidence_version=self.state['evidence_bundle']['evidence_version'],
            plan={'plan_name':'基础医疗','insured_profile':{'age':30},'items':[
                {'product_id':1,'product_name':'模型错误名字','category':'medical','annual_premium_budget':'1000.00',
                 'recommendation_reason':'等待期90天。[ref-1] 预算仅供参考，需核保。'}]},
            evidence_refs=[{'product_id':1,'source_ids':['ref-1'],
                'claim_ids':[item['claim_id'] for item in self.state['evidence_bundle']['result']['findings']
                             if item['product_id']==1]}])

    async def submit_proposal(self, proposal=None):
        @asynccontextmanager
        async def sessions():
            yield object()
        async def normalize(data):
            payload=data.model_dump()
            payload['items'][0]['product_name']='权威医疗险'
            return InsurancePlanCreate.model_validate(payload)
        with (patch.object(tool_flow,'AsyncSessionFactory',sessions),
              patch.object(tool_flow,'InsurancePlanService',return_value=SimpleNamespace(prepare_draft=normalize))):
            result=await self.submit.coroutine(proposal or self.proposal(),self.runtime())
        self.apply(result)
        return result

    async def test_only_real_research_and_independent_review_create_a_confirmable_draft(self):
        await self.research_first()
        self.assertNotIn('pending_plan', {k:v for k,v in self.state.items() if v is not None})
        await self.submit_proposal()
        self.assertEqual(self.state['pending_plan']['items'][0]['product_name'],'权威医疗险')
        flow.require_reviewed_plan(self.state)
        task = self.reviewer.ainvoke.call_args.args[0]['messages'][0].text
        self.assertIn('权威医疗险',task)
        self.assertNotIn('模型错误名字',task)
        self.assertNotIn('pending_plan',task)

    async def test_unknown_reference_never_reaches_review_or_confirmation(self):
        await self.research_first()
        proposal=self.proposal()
        proposal.evidence_refs[0].source_ids=['ref-forged']
        await self.submit_proposal(proposal)
        self.assertIsNone(self.state.get('pending_plan'))
        self.assertEqual(self.reviewer.ainvoke.await_count,0)

    async def test_unresolved_user_question_requires_clarification_before_any_review(self):
        await self.research_first()
        proposal=self.proposal()
        proposal.unresolved_questions=['请确认是否有基本医保']
        await self.submit_proposal(proposal)
        self.assertEqual(self.state['repair_target'],'user')
        self.assertTrue(self.state['collaboration_blocked'])
        self.assertEqual(self.state['review_report']['decision'],'NEED_USER')
        self.assertEqual(self.reviewer.ainvoke.await_count,0)

    async def test_three_invalid_proposals_stop_without_an_extra_submission(self):
        await self.research_first()
        proposal=self.proposal()
        proposal.evidence_refs[0].source_ids=['ref-forged']
        for _ in range(3):
            await self.submit_proposal(proposal)
        self.assertTrue(self.state['collaboration_blocked'])
        self.assertEqual(self.state['review_attempts'],3)
        self.assertEqual(self.reviewer.ainvoke.await_count,0)

    async def test_new_tools_return_correctable_schema_errors_without_running_agents(self):
        for candidate, args in ((self.research,{'request':{'requirements':''}}),
                                (self.submit,{'proposal':{'case_version':'forged'}})):
            output=await candidate.ainvoke({'type':'tool_call','name':candidate.name,'id':'bad','args':args})
            self.assertIsInstance(output,ToolMessage)
            self.assertEqual(output.status,'error')
        self.assertEqual(self.researcher.ainvoke.await_count,0)
        self.assertEqual(self.reviewer.ainvoke.await_count,0)

    async def test_changed_user_facts_route_to_research_instead_of_stale_planning(self):
        await self.research_first()
        proposal=self.proposal()
        self.state['messages'].append(HumanMessage('预算改为1000元'))
        await self.submit_proposal(proposal)
        self.assertEqual(self.state['repair_target'],'research')
        self.assertEqual(self.reviewer.ainvoke.await_count,0)

    async def test_parallel_collaboration_batch_cannot_race_version_or_counter_updates(self):
        self.state['messages'].append(AIMessage('',tool_calls=[
            {'name':'research_products','args':{},'id':'one'},
            {'name':'research_products','args':{},'id':'two'}]))
        first=await self.research.coroutine(self.request,self.runtime())
        second=await self.research.coroutine(self.request,self.runtime())
        self.assertEqual(set(first.update),{'messages'})
        self.assertEqual(set(second.update),{'messages'})
        self.assertEqual(self.researcher.ainvoke.await_count,0)

    async def test_plain_text_pass_is_not_a_review_approval(self):
        await self.research_first()
        self.reviewer.ainvoke.return_value={'messages':[AIMessage('PASS，已经检查过了')]}
        await self.submit_proposal()
        self.assertIsNone(self.state.get('pending_plan'))
        self.assertIsNone(self.state.get('review_approval'))
        self.assertEqual(self.state['review_report']['decision'],'RETURN')

    async def test_research_without_actual_tool_evidence_cannot_reach_confirmation(self):
        self.researcher.ainvoke.return_value['messages']=[]
        await self.research_first()
        self.assertIsNone(self.state.get('evidence_bundle'))
        self.assertIsNone(self.state.get('pending_plan'))
        self.assertEqual(self.state['repair_target'],'research')

    async def test_research_issue_forces_new_evidence_before_resubmission(self):
        await self.research_first()
        self.reviewer.ainvoke.return_value={'structured_response':ReviewReport(decision='RETURN',summary='条款缺失',issues=[
            {'code':'gap','location':'items[0]','message':'请补查免责','repair_target':'research'}])}
        await self.submit_proposal()
        self.assertIsNone(self.state.get('pending_plan'))
        self.assertEqual(self.state['repair_target'],'research')
        await self.submit_proposal()
        self.assertEqual(self.reviewer.ainvoke.await_count,1)
        old_version=self.state['evidence_bundle']['evidence_version']
        await self.research_first()
        self.assertNotEqual(old_version,self.state['evidence_bundle']['evidence_version'])
        self.reviewer.ainvoke.return_value=None
        await self.submit_proposal()
        flow.require_reviewed_plan(self.state)

    async def test_planning_repairs_stop_after_two_revisions(self):
        await self.research_first()
        self.reviewer.ainvoke.return_value={'structured_response':ReviewReport(decision='RETURN',summary='预算不符',issues=[
            {'code':'budget','location':'items[0]','message':'超过用户预算','repair_target':'planner'}])}
        for _ in range(6):
            await self.submit_proposal()
        self.assertEqual(self.reviewer.ainvoke.await_count,3)
        self.assertTrue(self.state['collaboration_blocked'])
        self.assertIsNone(self.state.get('pending_plan'))

    async def test_unknown_user_facts_block_same_turn_retries(self):
        await self.research_first()
        self.reviewer.ainvoke.return_value={'structured_response':ReviewReport(decision='NEED_USER',summary='需补充事实',issues=[
            {'code':'age','location':'insured_profile','message':'年龄未确认','repair_target':'user'}])}
        await self.submit_proposal()
        await self.research_first()
        await self.submit_proposal()
        self.assertEqual(self.reviewer.ainvoke.await_count,1)
        self.assertEqual(self.researcher.ainvoke.await_count,1)
        self.assertIsNone(self.state.get('pending_plan'))

    async def test_user_evidence_or_draft_changes_invalidate_review(self):
        await self.research_first()
        await self.submit_proposal()
        for field in ('user','case','evidence','draft','proposal'):
            changed=copy.deepcopy(self.state)
            if field=='user':
                changed['messages'].append(HumanMessage('预算改为500元'))
            elif field=='case':
                changed['user_case']['request']['requirements']='篡改用户需求'
            elif field=='evidence':
                changed['evidence_bundle']['sources']['ref-1']['content']='篡改条款'
            elif field=='proposal':
                changed['plan_proposal']['tradeoffs']=['改变取舍']
            else:
                changed['pending_plan']['items'][0]['annual_premium_budget']='2500.00'
            with self.subTest(field=field), self.assertRaises(StalePlanDecisionError):
                flow.require_reviewed_plan(changed)


if __name__ == '__main__':
    unittest.main()
