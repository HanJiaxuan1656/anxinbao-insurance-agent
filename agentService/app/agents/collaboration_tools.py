"""The advisor delegates research and review; only code releases a draft."""
import json
from uuid import uuid4
from langchain.tools import ToolRuntime, tool
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from app.agents.collaboration import (
    MAX_RESEARCH_ATTEMPTS, MAX_REVIEW_ATTEMPTS, build_user_case, collect_evidence,
    reset_collaboration, review_approval, validate_proposal, ResearchRequiredError, UserInfoRequiredError,
    validate_case_constraints,
    FactsUpdateRequiredError,
)
from app.agents.contracts import EvidenceBundle, PlanProposal, ResearchRequest, ResearchResult, ReviewReport, UserCase
from app.agents.schemas import InsuranceAgentContext
from app.agents.tools import emit_additional_info
from app.agents.tools import _validation_error_message
from app.core.exceptions import ApplicationError
from app.core.logging import get_logger
from app.infra.database import AsyncSessionFactory
from app.modules.insurance_plan.service import InsurancePlanService
from app.modules.insurance_plan.exceptions import InvalidPlanProductsError
from langgraph.types import Command
from app.agents.evidence import merge_review_evidence
from app.agents.source_reuse import bounded_source_cache, refresh_reusable_sources

logger = get_logger(__name__)

NO_EVIDENCE_INSTRUCTION = (
    "本轮没有取得可核验的条款证据。只说明当前缺口、需要用户补充的信息或建议转人工；"
    "禁止给出产品类别、投保年龄上限、保费是否足够、产品名称或任何未经条款核验的数字，"
    "不要写基于常识的方向性说明，也不生成方案确认卡。"
    "不要向用户复述内部校验错误或要求用户照读固定句子，用自然语言追问。"
)


def stage(name: str, status: str, message: str) -> None:
    emit_additional_info({'workflow_stage': {'stage': name, 'status': status, 'message': message}})


def result(runtime, payload: dict, *, guard: bool = False, **update) -> Command:
    if guard:
        payload = {**payload, 'instruction': NO_EVIDENCE_INSTRUCTION}
    return Command(update={**update, 'messages': [ToolMessage(
        content=json.dumps(payload, ensure_ascii=False), tool_call_id=runtime.tool_call_id,
    )]})


def review_task_view(case: dict, evidence: dict, proposal: dict) -> dict:
    """Temporary reviewer input: keep only the products the proposal cites.

    The parent state keeps the full EvidenceBundle; this projection only shrinks
    the model input. Sources of the selected products stay intact so the reviewer
    can still spot missing limits or exclusions.
    """
    selected = {
        ref.get('product_id') for ref in (proposal.get('evidence_refs') or [])
        if isinstance(ref, dict) and isinstance(ref.get('product_id'), int)
    }
    case_view = dict(case)
    case_view.pop('dialogue', None)  # user_messages already carries the exact wording
    if not selected:
        return {'case': case_view, 'evidence': evidence, 'proposal': proposal}
    evidence_view = dict(evidence)
    evidence_view['products'] = [
        product for product in (evidence.get('products') or [])
        if isinstance(product, dict) and product.get('id') in selected
    ]
    evidence_view['sources'] = {
        ref: source for ref, source in (evidence.get('sources') or {}).items()
        if isinstance(source, dict) and source.get('product_id') in selected
    }
    return {'case': case_view, 'evidence': evidence_view, 'proposal': proposal}


def internal_config(runtime) -> dict:
    # Preserve callbacks and tracing, but never inherit a persisted child task.
    config = dict(runtime.config)
    config['tags'] = [*config.get('tags', []), 'insurance_internal']
    # Middleware adds graph steps beyond model/tool rounds. The separate tool
    # limit still permits at most twelve reads; leave enough steps to finish.
    config['recursion_limit'] = 64
    return config


def parallel_collaboration_requested(runtime) -> bool:
    last = next((m for m in reversed(runtime.state.get('messages', [])) if isinstance(m, AIMessage)), None)
    return last is not None and sum(call['name'] in ('research_products', 'submit_plan_proposal')
                                   for call in last.tool_calls) > 1


def create_collaboration_tools(researcher, reviewer):
    @tool
    async def research_products(request: ResearchRequest, runtime: ToolRuntime[InsuranceAgentContext]) -> Command:
        """把明确用户需求交给产品研究Agent，取得当前版本候选产品和真实条款证据。

        推荐前必须调用；条款咨询也调用，purpose=question。不编造用户事实或产品ID。
        requirements描述用户实际需求，questions指定待查问题；返回case/evidence版本供规划使用。
        复核退回research时，先补充研究再重新规划；本工具无保存或删除权限。
        """
        if parallel_collaboration_requested(runtime):
            return result(runtime, {'status':'RETURN','message':'研究与方案提交必须逐次执行，每次只调用一个协作工具。'})
        try:
            case = build_user_case(runtime.state, request)
        except ValueError as error:
            return result(runtime, {'status': 'RETURN', 'repair_target': 'planner',
                          'message': str(error)}, pending_plan=None, review_approval=None)
        state = runtime.state
        new_case = not state.get('user_case') or state['user_case']['version'] != case.version
        if new_case:
            state = {**state, **reset_collaboration()}
        if state.get('collaboration_blocked'):
            return result(runtime, {'status': 'STOP', 'message': '本轮已停止，请向用户说明缺口或追问，不要再调用协作工具。'},
                          guard=True)
        count = state.get('research_attempts', 0)
        if count >= MAX_RESEARCH_ATTEMPTS:
            stage('stopped', 'blocked', '补充研究达到上限，需要进一步明确需求。')
            return result(runtime, {'status':'STOP', 'message':'本轮研究次数已达上限，请说明限制并请用户补充信息或转人工。'},
                          guard=True, collaboration_blocked=True, pending_plan=None, review_approval=None)
        reset_update = {key: value for key, value in reset_collaboration().items()
                        if key not in ('collaboration_blocked', 'repair_target')} if new_case else {}
        update = {**reset_update,
                  'user_case':case.model_dump(mode='json'), 'research_attempts':count+1,
                  'case_facts':case.facts.model_dump(mode='json'),
                  'review_attempts':state.get('review_attempts',0), 'pending_plan':None,
                  'review_approval':None, 'evidence_bundle':None, 'plan_proposal':None}
        try:
            validate_case_constraints(case)
        except FactsUpdateRequiredError as error:
            return result(runtime, {'status': 'RETURN', 'repair_target': 'planner',
                          'message': str(error), 'case_facts': case.facts.model_dump(mode='json')},
                          **update, collaboration_blocked=False, repair_target='planner')
        except UserInfoRequiredError as error:
            stage('needs_info', 'blocked', str(error))
            return result(runtime, {'status': 'needs_info', 'purpose': request.purpose,
                          'case_version': case.version, 'case_facts': case.facts.model_dump(mode='json'),
                          'questions': [str(error)]}, guard=True,
                          **update, collaboration_blocked=True, repair_target='user')
        verified_sources = {}
        if request.reuse_verified_sources:
            try:
                verified_sources = await refresh_reusable_sources(state.get('source_cache', {}), request.product_ids)
            except Exception as error:
                # Reuse is optional: a cache reload failure can never authorize
                # old evidence. The researcher must perform fresh reads instead.
                logger.warning('历史条款未能重新验证，改为本轮重新检索', error_type=type(error).__name__)
        stage('research', 'running', '产品研究员正在筛选产品并核对条款。')
        payload = {'case':case.model_dump(mode='json'), 'repair_report':state.get('review_report'),
                   'verified_sources': verified_sources}
        try:
            output = await researcher.ainvoke(
                {'messages':[HumanMessage(json.dumps(payload,ensure_ascii=False))]},
                internal_config(runtime), context=runtime.context,
            )
            research = ResearchResult.model_validate(output.get('structured_response'))
            evidence = collect_evidence(case,research,output.get('messages',[]), verified_sources=verified_sources)
        except ApplicationError:
            raise
        except Exception as error:
            logger.warning('产品研究未取得有效结构化证据', error_type=type(error).__name__)
            stage('research','blocked','研究证据不完整，暂不能生成方案。')
            return result(runtime, {'status':'EVIDENCE_GAP','message':'研究未取得有效证据，可缩小范围补查；不得猜测条款或生成确认卡。'},
                          guard=True, **update, collaboration_blocked=False, repair_target='research')
        update['evidence_bundle'] = evidence.model_dump(mode='json')
        update['source_cache'] = bounded_source_cache(state.get('source_cache'), evidence.sources)
        reused = {ref: source for ref, source in verified_sources.items() if ref in evidence.sources}
        if reused:
            emit_additional_info(reused)
        blocked = research.status == 'needs_info'
        if research.status == 'ready':
            stage('research','completed','候选产品和条款证据已整理完成。')
            if request.purpose == 'recommendation':
                stage('planning','running','方案顾问正在按需求和预算规划组合。')
        else:
            stage('needs_info' if blocked else 'research','blocked','需要补充用户信息。' if blocked else '当前条款证据存在缺口。')
        return result(runtime, {'status':research.status, 'purpose':request.purpose, 'case_version':case.version,
            'case_facts': case.facts.model_dump(mode='json'),
            'evidence_bundle':evidence.model_dump(mode='json'),
            'instruction':'按当前证据规划后调用submit_plan_proposal；条款问答直接引用本版source_id。'},
            guard=research.status != 'ready',
            **update, collaboration_blocked=blocked, repair_target='user' if blocked else None)

    @tool
    async def submit_plan_proposal(proposal: PlanProposal, runtime: ToolRuntime[InsuranceAgentContext]) -> Command:
        """提交结构化方案给独立复核Agent；通过后才生成待用户确认的草稿，绝不直接保存。

        必须先research_products，用其case_version/evidence_version，所选产品逐项给evidence_refs。
        仅填写年缴预算参考，不称为实际报价或保证承保；列明取舍和未知事实。
        RETURN时按issues责任方补查或重规划；NEED_USER/STOP时立即追问或解释限制。
        本轮初稿后最多两次修订；用户明确新需求才开启下一轮。
        """
        if parallel_collaboration_requested(runtime):
            return result(runtime, {'status':'RETURN','message':'研究与方案提交必须逐次执行，每次只调用一个协作工具。'})
        state = runtime.state
        if state.get('collaboration_blocked'):
            return result(runtime,{'status':'STOP','message':'本轮协作已停止，请先向用户说明缺失信息或限制。'}, pending_plan=None, review_approval=None)
        if state.get('repair_target') == 'research':
            return result(runtime,{'status':'RETURN','repair_target':'research','message':'必须先research_products补齐证据，再提交新版本。'},pending_plan=None,review_approval=None)
        count = state.get('review_attempts',0)
        if count >= MAX_REVIEW_ATTEMPTS:
            stage('stopped','blocked','方案修订达到上限，暂不能提交确认。')
            return result(runtime,{'status':'STOP','message':'复核修订已达上限，请解释未解决问题或建议转人工。'},
                          collaboration_blocked=True,pending_plan=None,review_approval=None)
        update = {'review_attempts':count+1, 'pending_plan':None, 'review_approval':None}
        try:
            if not state.get('user_case') or not state.get('evidence_bundle'):
                raise ResearchRequiredError('尚未取得当前需求的研究证据，请先调用research_products')
            case = UserCase.model_validate(state.get('user_case'))
            evidence = EvidenceBundle.model_validate(state.get('evidence_bundle'))
            if build_user_case(state,case.request).version != case.version:
                raise ResearchRequiredError('用户需求已变化，旧证据和复核已失效')
            validate_proposal(case,evidence,proposal)
            async with AsyncSessionFactory() as session:
                normalized = await InsurancePlanService(session).prepare_draft(proposal.plan)
            proposal = proposal.model_copy(update={'plan':normalized})
        except (ValueError, KeyError) as error:
            target = ('user' if isinstance(error,UserInfoRequiredError) else
                      'research' if isinstance(error,(ResearchRequiredError,InvalidPlanProductsError)) else 'planner')
            blocked = target == 'user' or count+1 >= MAX_REVIEW_ATTEMPTS
            report = ReviewReport(decision='NEED_USER' if target=='user' else 'RETURN',summary='确定性校验未通过',issues=[{
                'code':'invalid_proposal','location':'plan','message':str(error),'repair_target':target}])
            stage('needs_info' if target=='user' else 'planning','blocked',
                  '方案需要您补充确认信息。' if target=='user' else '方案校验未通过，需要调整后重新提交。')
            if blocked and target!='user':
                stage('stopped','blocked','方案修订达到上限，暂不能提交确认。')
            return result(runtime,report.model_dump(mode='json'),**update,
                          review_report=report.model_dump(mode='json'),repair_target=target,collaboration_blocked=blocked)
        stage('planning','completed','方案初稿已完成，产品和引用校验通过。')
        if count:
            stage('revision','completed','方案已按上一轮问题修订，开始重新复核。')
        stage('review','running','独立复核员正在核对原始需求、条款与方案。')
        try:
            output = await reviewer.ainvoke({'messages':[HumanMessage(json.dumps(
                review_task_view(case.model_dump(mode='json'),
                                 evidence.model_dump(mode='json'),
                                 proposal.model_dump(mode='json')),
                ensure_ascii=False))]},internal_config(runtime),context=runtime.context)
            report = ReviewReport.model_validate(output.get('structured_response'))
            evidence = merge_review_evidence(evidence, report, output.get('messages', []), proposal=proposal)
            proposal = proposal.model_copy(update={'evidence_version': evidence.evidence_version})
        except ApplicationError:
            raise
        except Exception as error:
            logger.warning('独立复核未完成', error_type=type(error).__name__)
            report = ReviewReport(decision='RETURN',summary='独立复核未取得有效结论',issues=[{
                'code':'review_unavailable','location':'review','message':'复核未完成，不能提交确认，可在次数上限内重试或说明限制。',
                'repair_target':'planner'}])
        update.update(plan_proposal=proposal.model_dump(mode='json'),review_report=report.model_dump(mode='json'),
                      evidence_bundle=evidence.model_dump(mode='json'),
                      source_cache=bounded_source_cache(state.get('source_cache'), evidence.sources))
        if report.decision != 'PASS':
            target = 'user' if report.decision == 'NEED_USER' else (
                'research' if any(issue.repair_target=='research' for issue in report.issues) else 'planner')
            blocked = target=='user' or count+1>=MAX_REVIEW_ATTEMPTS
            stage('needs_info' if target=='user' else 'review','blocked',
                  '复核需要用户补充信息。' if target=='user' else '复核发现问题，方案暂不提交确认。')
            if blocked and target!='user':
                stage('stopped','blocked','方案修订达到上限，需要进一步协助。')
            return result(runtime,report.model_dump(mode='json'),**update,repair_target=target,collaboration_blocked=blocked)
        draft = normalized.model_dump(mode='json')
        draft['_draft_id'] = uuid4().hex
        update.update(pending_plan=draft,review_approval=review_approval(case,evidence,proposal,draft,report),repair_target=None)
        stage('review','completed','独立复核通过。')
        stage('awaiting_confirmation','completed','当前版本已通过复核，等待您确认保存。')
        return result(runtime,{'status':'PASS','message':'已通过独立复核，草稿等待用户确认；尚未保存。请简短通知，不要重复输出方案。'},**update)

    for delegated_tool in (research_products,submit_plan_proposal):
        delegated_tool.handle_validation_error = _validation_error_message
    return research_products, submit_plan_proposal
