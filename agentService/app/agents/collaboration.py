"""Deterministic evidence provenance, version checks and review approval."""
import hashlib
import json
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import uuid4
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from app.agents.contracts import EvidenceBundle, PlanProposal, ResearchRequest, ResearchResult, UserCase
from app.modules.insurance_plan.confirmation import StalePlanDecisionError
from app.modules.insurance_plan.schemas import InsurancePlanCreate
from app.agents.facts import apply_fact_updates, active_fact_conflicts, confirmed_budget, pending_budget_turns
from app.agents.evidence import (
    validate_findings, validate_claim_refs, merge_review_evidence, collect_tool_sources,
    source_snapshot,
)

MAX_REVIEW_ATTEMPTS = 3  # initial proposal plus at most two repairs
MAX_RESEARCH_ATTEMPTS = 3


class ResearchRequiredError(ValueError):
    """The planner cannot repair a missing or stale evidence version."""


class UserInfoRequiredError(ValueError):
    """Only the user can resolve an explicitly unknown personal fact."""


class FactsUpdateRequiredError(ValueError):
    """The advisor must record an already-provided new budget before planning."""


def fingerprint(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), default=str)
    return hashlib.sha256(encoded.encode('utf-8')).hexdigest()


def reset_collaboration() -> dict[str, Any]:
    return dict(user_case=None, evidence_bundle=None, plan_proposal=None, review_report=None,
                review_approval=None, review_attempts=0, research_attempts=0,
                collaboration_blocked=False, repair_target=None)


def _is_user_fact(message) -> bool:
    return (isinstance(message, HumanMessage)
            and not message.additional_kwargs.get('context_internal')
            and (not message.additional_kwargs.get('context_decision')
                 or message.additional_kwargs.get('context_feedback')))


def _prior_candidates(messages: list) -> list[dict]:
    """Keep ordering needed to interpret 'the second one' from an earlier turn."""
    current_start = max((i for i,m in enumerate(messages) if _is_user_fact(m)),default=0)
    turn, selected_turn, products, calls = 0, None, {}, {}
    for message in messages[:current_start]:
        if _is_user_fact(message):
            turn += 1
        if isinstance(message, AIMessage):
            calls.update({call['id']:call for call in message.tool_calls})
        if not isinstance(message,ToolMessage) or message.status != 'success':
            continue
        try:
            data = json.loads(message.text)
        except (TypeError, ValueError):
            continue
        candidates = None
        if message.name == 'query_candidate_products' and isinstance(data,list):
            candidates = data
        elif message.name == 'research_products' and isinstance(data,dict):
            bundle = data.get('evidence_bundle') or {}
            purpose = calls.get(message.tool_call_id,{}).get('args',{}).get('request',{}).get('purpose',data.get('purpose','recommendation'))
            if purpose == 'recommendation' and data.get('status') == 'ready' and bundle.get('result',{}).get('status') == 'ready':
                candidates = bundle.get('products')
        if not candidates:
            continue
        if selected_turn != turn:
            products, selected_turn = {}, turn
        for product in candidates:
            if isinstance(product,dict) and isinstance(product.get('id'),int):
                products[product['id']] = {key:product[key] for key in
                    ('id','name','category','min_premium','max_premium') if key in product}
    return list(products.values())


def build_user_case(state: dict, request: ResearchRequest) -> UserCase:
    """Keep user facts and public dialogue, never another agent's tool transcript."""
    users, dialogue, profile = [], [], {}
    for message in state.get('messages', []):
        if message.additional_kwargs.get('context_internal'):
            continue
        if message.additional_kwargs.get('context_decision') and not message.additional_kwargs.get('context_feedback'):
            continue
        if isinstance(message, HumanMessage):
            users.append(message.text)
            dialogue.append({'role': 'user', 'content': message.text})
        elif isinstance(message, AIMessage) and not message.tool_calls and message.text:
            dialogue.append({'role': 'assistant', 'content': message.text})
        elif isinstance(message, ToolMessage) and message.name == 'find_personal_profile' and message.status == 'success':
            try:
                parsed = json.loads(message.text)
                if isinstance(parsed, dict):
                    profile = parsed
            except (TypeError, ValueError):
                pass
    prior_candidates = _prior_candidates(state.get('messages', []))
    facts = apply_fact_updates(state.get('case_facts'), request.fact_updates, users,
                               active_subject_id=request.insured_subject_id)
    version = fingerprint({'users': users, 'profile': profile, 'prior_candidates':prior_candidates,
                           'facts': facts.model_dump(mode='json'),
                           'insured_subject_id': request.insured_subject_id})
    return UserCase(version=version, user_messages=users, dialogue=dialogue, profile=profile,
                    prior_candidates=prior_candidates, request=request, facts=facts)


def collect_evidence(case: UserCase, result: ResearchResult, messages: list, *,
                     verified_sources: dict | None = None) -> EvidenceBundle:
    """Only actual successful tool results may introduce product/source identities."""
    # Only the server's fresh database reload may contribute reusable sources.
    # A model cannot introduce this keyword through the collaboration tool.
    used_refs = {ref for finding in result.findings for ref in finding.source_ids}
    calls, products, seen_calls = {}, {}, set()
    sources = {ref: dict(source) for ref, source in (verified_sources or {}).items() if ref in used_refs}
    for message in messages:
        if isinstance(message, AIMessage):
            for call in message.tool_calls:
                if call['id'] in seen_calls:
                    calls.pop(call['id'], None)
                else:
                    calls[call['id']] = call
                    seen_calls.add(call['id'])
        if not isinstance(message, ToolMessage):
            continue
        call = calls.pop(message.tool_call_id, None)
        if (message.status != 'success' or not call
                or call['name'] not in ('query_candidate_products', 'query_product_clause')):
            continue
        if message.name not in (None, call['name']):
            continue
        try:
            data = json.loads(message.text)
        except (TypeError, ValueError):
            continue
        if call['name'] == 'query_candidate_products' and isinstance(data, list):
            for product in data:
                if (isinstance(product, dict) and isinstance(product.get('id'), int)
                        and product['id'] > 0 and product.get('name') and product.get('category')):
                    products[product['id']] = product
    for ref, source in collect_tool_sources(messages).items():
        if ref in sources and source_snapshot(sources[ref]) != source_snapshot(source):
            raise ValueError('同一个来源编号不能覆盖不同的原文')
        sources[ref] = source
    if len(products) > 24:
        raise ValueError('候选产品过多，请缩小研究范围')
    for finding in result.findings:
        if case.request.purpose == 'recommendation' and finding.product_id not in products:
            raise ValueError('研究结论使用了未实际查询的候选产品')
        for ref in finding.source_ids:
            if ref not in sources or sources[ref]['product_id'] != finding.product_id:
                raise ValueError('研究结论的引用缺失或属于其他产品')
    if result.status == 'ready' and (not result.findings or not sources):
        raise ValueError('研究未取得可定位的条款证据')
    if result.status == 'ready' and case.request.purpose == 'recommendation' and not products:
        raise ValueError('推荐研究必须实际查询候选产品')
    result = result.model_copy(update={'findings': validate_findings(result.findings, sources)})
    return EvidenceBundle(case_version=case.version, evidence_version=uuid4().hex,
                          products=list(products.values()), sources=sources, result=result)


def validate_case_constraints(case: UserCase, plan: InsurancePlanCreate | None = None) -> None:
    """Enforce known per-person facts without treating unknowns as eligibility."""
    subject = case.request.insured_subject_id
    if case.request.purpose == 'recommendation' and not subject:
        raise UserInfoRequiredError('请明确本次方案对应哪位被保险人，再使用其已确认事实')
    if subject and not any(record.subject_id == subject for record in case.facts.records):
        raise UserInfoRequiredError('本次被保险人没有可核实的事实记录，请先确认身份')
    if active_fact_conflicts(case.facts, subject):
        raise UserInfoRequiredError('用户事实存在冲突，请逐项确认并明确替换原记录')
    if not subject:
        return
    if pending_budget_turns(case.facts, case.user_messages, subject):
        raise FactsUpdateRequiredError('用户后续已提到新的预算，请先按真实原话补齐或澄清事实记录，不能静默沿用旧预算')
    budget = confirmed_budget(case.facts, subject)
    if case.request.purpose == 'recommendation' and budget is None:
        raise UserInfoRequiredError('请确认本次被保险人的年缴预算上限，再生成预算分配方案')
    if plan is None:
        return
    if budget is not None:
        if any(item.annual_premium_budget is None for item in plan.items):
            raise ValueError('用户已确认预算时，每个产品都必须填写年缴预算分配参考')
        total = sum((item.annual_premium_budget for item in plan.items), Decimal('0'))
        if total > budget:
            raise ValueError(f'方案年缴预算分配合计{total}元，超过用户已确认上限{budget}元')
    profile_subject = plan.insured_profile.get('subject_id')
    if profile_subject is not None and profile_subject != subject:
        raise ValueError('方案画像与本次被保险人不一致')
    for record in case.facts.records:
        if record.subject_id != subject or record.status != 'confirmed':
            continue
        if record.field == 'age' and 'age' in plan.insured_profile:
            try:
                same_age = Decimal(str(plan.insured_profile['age'])) == Decimal(record.value)
            except (InvalidOperation, TypeError, ValueError):
                same_age = False
            if not same_age:
                raise ValueError('方案年龄与用户已确认年龄不一致')


def validate_proposal(case: UserCase, evidence: EvidenceBundle, proposal: PlanProposal) -> None:
    if (proposal.case_version != case.version or evidence.case_version != case.version
            or proposal.evidence_version != evidence.evidence_version):
        raise ResearchRequiredError('用户需求或证据版本已变化，请重新研究并规划')
    if evidence.result.status != 'ready' or case.request.purpose != 'recommendation':
        raise ResearchRequiredError('当前研究不能支持生成方案，请先补齐推荐证据')
    if proposal.unresolved_questions:
        raise UserInfoRequiredError('方案仍有待用户确认的问题：' + '；'.join(proposal.unresolved_questions))
    validate_case_constraints(case, proposal.plan)
    candidates = {product['id'] for product in evidence.products}
    refs = {item.product_id: item.source_ids for item in proposal.evidence_refs}
    ids = {item.product_id for item in proposal.plan.items}
    if len(refs) != len(proposal.evidence_refs) or set(refs) != ids or not ids <= candidates:
        raise ValueError('每个方案产品必须来自本版候选并有且仅有一组证据引用')
    for product_id, source_ids in refs.items():
        if any(ref not in evidence.sources or evidence.sources[ref]['product_id'] != product_id for ref in source_ids):
            raise ValueError('方案引用缺失或与产品不匹配')
    validate_findings(evidence.result.findings, evidence.sources)
    validate_claim_refs(proposal, evidence)


def review_approval(case: UserCase, evidence: EvidenceBundle, proposal: PlanProposal, draft: dict, report) -> dict:
    """Server-only seal over exact displayed data, proposal and evidence versions."""
    return {
        'case_version': case.version, 'evidence_version': evidence.evidence_version,
        'case_hash': fingerprint(case.model_dump(mode='json')),
        'proposal_version': uuid4().hex, 'draft_id': draft['_draft_id'],
        'plan_hash': fingerprint(InsurancePlanCreate.model_validate(draft).model_dump(mode='json')),
        'evidence_hash': fingerprint(evidence.model_dump(mode='json')),
        'proposal_hash': fingerprint(proposal.model_dump(mode='json')),
        'review_hash': fingerprint(report.model_dump(mode='json')),
    }


def require_reviewed_plan(state: dict) -> None:
    try:
        approval = state['review_approval']
        case = UserCase.model_validate(state['user_case'])
        evidence = EvidenceBundle.model_validate(state['evidence_bundle'])
        proposal = PlanProposal.model_validate(state['plan_proposal'])
        draft = state['pending_plan']
        validate_proposal(case, evidence, proposal)
        messages = state.get('messages', [])
        if messages and messages[-1].additional_kwargs.get('context_decision'):
            messages = messages[:-1]
        if messages and build_user_case({**state, 'messages':messages}, case.request).version != case.version:
            raise ValueError('用户需求已变化')
        # Confirmation/rejection control messages are appended before resume;
        # verify facts before those decisions, but never ignore new user needs.
        from app.agents.contracts import ReviewReport
        report = ReviewReport.model_validate(state['review_report'])
        merge_review_evidence(evidence, report, [], proposal=proposal)
        if (report.decision != 'PASS' or not approval or not approval.get('proposal_version')
                or approval['case_version'] != case.version
                or approval['case_hash'] != fingerprint(case.model_dump(mode='json'))
                or approval['evidence_version'] != evidence.evidence_version
                or approval['draft_id'] != draft['_draft_id']
                or approval['plan_hash'] != fingerprint(InsurancePlanCreate.model_validate(draft).model_dump(mode='json'))
                or approval['evidence_hash'] != fingerprint(evidence.model_dump(mode='json'))
                or approval['proposal_hash'] != fingerprint(proposal.model_dump(mode='json'))
                or approval.get('review_hash') != fingerprint(report.model_dump(mode='json'))):
            raise ValueError('复核版本不匹配')
    except (KeyError, TypeError, ValueError) as error:
        raise StalePlanDecisionError from error
