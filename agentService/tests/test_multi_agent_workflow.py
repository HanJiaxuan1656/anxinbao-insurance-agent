"""Exercise actual advisor tools, subgraph state and user confirmation offline."""
import json
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import START, END, StateGraph
from langgraph.types import Command
from pydantic import Field
from app.agents import insurance_advisor, orchestrator, collaboration_tools
from app.agents.collaboration import require_reviewed_plan
from app.agents.contracts import ResearchResult
from app.agents.schemas import InsuranceAgentContext, InsuranceAgentState
from app.modules.insurance_plan.schemas import InsurancePlanCreate
from tests.test_collaboration import researched_messages
from tests.collaboration_fixtures import grounded_fact_updates, supported_review_report, install_current_evidence_store


class PlanningModel(FakeMessagesListChatModel):
    seen_tools: list[str] = Field(default_factory=list)

    def bind_tools(self, tools, **kwargs):
        self.seen_tools[:] = [getattr(tool,'name',None) or tool.get('function',{}).get('name') for tool in tools]
        return self

    def _generate(self,messages,stop=None,run_manager=None,**kwargs):
        last=messages[-1]
        if isinstance(last,ToolMessage) and last.status=='error':
            answer=AIMessage('协作工具不可用。')
        elif isinstance(last,ToolMessage) and last.name=='research_products':
            data=json.loads(last.text)
            proposal={'case_version':data['case_version'],'evidence_version':data['evidence_bundle']['evidence_version'],
                'plan':{'plan_name':'医疗保障','insured_profile':{'age':30},'items':[
                    {'product_id':1,'product_name':'模型旧名字','category':'medical',
                     'annual_premium_budget':'1000.00','recommendation_reason':'等待期90天。[ref-1]预算仅供参考。'}]},
                'evidence_refs':[{'product_id':1,'source_ids':['ref-1'],
                    'claim_ids':[item['claim_id'] for item in data['evidence_bundle']['result']['findings']
                                 if item['product_id']==1]}]}
            answer=AIMessage('',tool_calls=[{'name':'submit_plan_proposal','args':{'proposal':proposal},'id':'submit'}])
        elif isinstance(last,ToolMessage) and last.name=='submit_plan_proposal':
            answer=AIMessage('方案已通过复核，请在确认卡中决定是否保存。')
        else:
            quote = next(message.text for message in reversed(messages) if isinstance(message, HumanMessage))
            answer=AIMessage('',tool_calls=[{'name':'research_products','args':{'request':{
                'requirements':'30岁，医疗保障，年预算3000元','categories':['medical'],
                'insured_subject_id':'self','fact_updates':grounded_fact_updates(quote)}},'id':'research'}])
        return ChatResult(generations=[ChatGeneration(message=answer)])


class MultiAgentWorkflowTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.clauses = install_current_evidence_store(self)

    async def test_three_roles_reach_confirmation_then_save_once_without_bypass_tools(self):
        model=PlanningModel(responses=[])
        researcher=SimpleNamespace(ainvoke=AsyncMock(return_value={
            'structured_response':ResearchResult(status='ready',summary='条款已查',findings=[
                {'product_id':1,'statement':'等待期90天','source_ids':['ref-1'],
                 'quotes':[{'source_id':'ref-1','quote':'等待期90天'}]}]),'messages':researched_messages()}))
        async def review(payload, *args, **kwargs):
            return {'structured_response': supported_review_report(json.loads(payload['messages'][0].text), '通过')}
        reviewer=SimpleNamespace(ainvoke=AsyncMock(side_effect=review))
        @asynccontextmanager
        async def sessions():
            yield object()
        async def normalize(plan):
            data=plan.model_dump()
            data['items'][0]['product_name']='权威医疗险'
            return InsurancePlanCreate.model_validate(data)
        saved=[]
        async def save(**kwargs):
            saved.append(kwargs)
            return 'saved-once'
        with (patch.object(insurance_advisor,'build_chat_model',return_value=model),
              patch.object(insurance_advisor,'init_product_researcher',return_value=researcher,create=True),
              patch.object(insurance_advisor,'init_plan_reviewer',return_value=reviewer,create=True),
              patch('app.agents.middleware.AsyncSessionFactory',sessions),
              patch('app.agents.middleware.InsurancePlanService',return_value=SimpleNamespace(
                  find_personal_profile=AsyncMock(return_value={'profiles':[],'has_profile':False}))),
              patch.object(collaboration_tools,'AsyncSessionFactory',sessions),
              patch.object(collaboration_tools,'InsurancePlanService',return_value=SimpleNamespace(prepare_draft=normalize)),
              patch.object(orchestrator,'AsyncSessionFactory',sessions),
              patch.object(orchestrator,'InsurancePlanService',return_value=SimpleNamespace(create_plan=save))):
            advisor=insurance_advisor.init_insurance_advisor()
            builder=StateGraph(InsuranceAgentState,context_schema=InsuranceAgentContext)
            builder.add_node('recommendation_plan',advisor)
            builder.add_node('confirm_plan',orchestrator.confirm_plan_node)
            builder.add_edge(START,'recommendation_plan')
            builder.add_conditional_edges('recommendation_plan',orchestrator.route_after_recommendation)
            builder.add_edge('confirm_plan',END)
            graph=builder.compile(checkpointer=InMemorySaver())
            config={'configurable':{'thread_id':'three-role-flow'}}
            context=InsuranceAgentContext(user_id=7)
            await graph.ainvoke({'messages':[HumanMessage('我30岁，推荐医疗险，年预算3000元')]},config,context=context)
            snapshot=await graph.aget_state(config)
            self.assertEqual(len(snapshot.interrupts),1,'only reviewed drafts may be confirmed')
            require_reviewed_plan(snapshot.values)
            self.assertEqual(saved,[])
            self.assertIn('research_products',model.seen_tools)
            self.assertIn('submit_plan_proposal',model.seen_tools)
            self.assertNotIn('save_insurance_plan',model.seen_tools)
            self.assertNotIn('query_product_clause',model.seen_tools)
            self.assertNotIn('query_candidate_products',model.seen_tools)
            await graph.ainvoke(Command(resume={'action':'approve','draft_id':snapshot.values['pending_plan']['_draft_id']}),
                                config,context=context)
            self.assertEqual(len(saved),1)
            self.assertEqual(saved[0]['user_id'],7)
            self.assertEqual(saved[0]['data'].items[0].product_name,'权威医疗险')


if __name__=='__main__':
    unittest.main()
