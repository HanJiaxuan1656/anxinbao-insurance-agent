"""Build server-reviewed plan states without bypassing the real review guard."""
from decimal import Decimal
from contextlib import asynccontextmanager
from contextvars import ContextVar
from copy import deepcopy
import json
import hashlib
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import NAMESPACE_URL, uuid5
from langchain_core.messages import HumanMessage

from app.agents.collaboration import build_user_case, review_approval
from app.agents.contracts import (
    EvidenceBundle, EvidenceFinding, PlanProposal, ProductEvidence, ResearchRequest,
    ResearchResult, ReviewReport,
)
from app.modules.insurance_plan.schemas import InsurancePlanCreate
from app.agents.evidence import source_snapshot, validate_findings
from app.agents import source_reuse


_active_clause_store = ContextVar('active_test_clause_store', default=None)


class FixtureClauseStore:
    """Authoritative in-memory rows; unknown and retired revisions stay unusable."""

    def __init__(self):
        self.rows = {}
        self.active_revisions = {}
        self.product_clauses = {}
        self.queries = []
        self.original_pages = {}
        self.archives = {}
        store = self

        class Repository:
            def __init__(self, session):
                self.session = session

            async def list_current_by_ids(self, ids, *, lock_products=False):
                store.queries.append(dict(ids=list(ids), session=self.session, lock_products=lock_products))
                return [deepcopy(row) for chunk_id in ids
                        if (row := store.rows.get(chunk_id)) is not None
                        and row.revision_id == store.active_revisions.get(row.product_id)
                        and row.clause_name == store.product_clauses.get(row.product_id)
                        and store.original_pages.get((row.source_sha256, row.page_number)) == (
                            row.content, row.page_text_sha256, row.provenance_version, row.extractor_version)]

        self.repository = Repository

    def register(self, row):
        self.rows[str(row.id)] = deepcopy(row)
        self.active_revisions[row.product_id] = row.revision_id
        self.product_clauses[row.product_id] = row.clause_name
        digest = hashlib.sha256(row._fixture_pdf_bytes).hexdigest()
        self.original_pages[(digest, 1)] = (
            row._fixture_original_text, hashlib.sha256(row._fixture_original_text.encode('utf-8')).hexdigest(),
            'pdf_text_v1', 'pypdf:7.0.1')
        self.archives[digest] = row._fixture_pdf_bytes

    def archived_pdf_path(self, source_sha256):
        data = self.archives.get(source_sha256)
        if data is None or hashlib.sha256(data).hexdigest() != source_sha256:
            raise ValueError('离线测试PDF归档缺失或发生变更')
        return Path('offline-fixture-archive') / f'{source_sha256}.pdf'

    @asynccontextmanager
    async def sessions(self):
        yield object()


def install_current_evidence_store(test_case):
    """Replace only local storage boundaries while keeping the real verifier."""
    store = FixtureClauseStore()
    token = _active_clause_store.set(store)
    test_case.addCleanup(_active_clause_store.reset, token)
    for patcher in (patch.object(source_reuse, 'ParentChunkRepository', store.repository),
                    patch.object(source_reuse, 'AsyncSessionFactory', store.sessions),
                    patch.object(source_reuse, 'archived_pdf_path', store.archived_pdf_path)):
        patcher.start()
        test_case.addCleanup(patcher.stop)
    return store


def fixture_clause_chunk(*, product_id, content, clause_name='', section_path=()):
    """Publish a deterministic, explicit test row in the installed local store."""
    identity = json.dumps(dict(product_id=product_id, content=content, clause_name=clause_name,
                               section_path=list(section_path)), ensure_ascii=False, sort_keys=True)
    revision_id = uuid5(NAMESPACE_URL, 'hm-insurance-test-clause:' + identity)
    pdf_bytes = ('hm-insurance-test-pdf:' + identity).encode('utf-8')
    row = SimpleNamespace(id=uuid5(revision_id, 'parent-0'), revision_id=revision_id,
                          product_id=product_id, clause_name=clause_name,
                          section_path=list(section_path), content=content,
                          source_sha256=hashlib.sha256(pdf_bytes).hexdigest(), page_number=1,
                          page_text_sha256=hashlib.sha256(content.encode('utf-8')).hexdigest(),
                          provenance_version='pdf_text_v1', extractor_version='pypdf:7.0.1',
                          _fixture_pdf_bytes=pdf_bytes, _fixture_original_text=content)
    store = _active_clause_store.get()
    if store is not None:
        store.register(row)
    return row


def grounded_fact_updates(quote: str, budget: str = '3000') -> list[dict]:
    """Extract only the explicit self identity and yearly amount in a test user turn."""
    return [dict(subject_id='self', subject_label='我', field=field, value=value,
                 source_quote=quote, confirmed=True)
            for field, value in (('insured_person', '我'), ('annual_budget', budget))]


def supported_review_report(task: dict, summary: str = '离线测试方案复核通过。') -> ReviewReport:
    """Check precisely the claims selected by the actual reviewer task."""
    selected = {claim_id for ref in task['proposal']['evidence_refs'] for claim_id in ref['claim_ids']}
    return ReviewReport(decision='PASS', summary=summary, claim_checks=[
        dict(claim_id=finding['claim_id'], status='supported', source_ids=finding['source_ids'],
             summary='逐字核对本条主张的产品条款。')
        for finding in task['evidence']['result']['findings'] if finding['claim_id'] in selected
    ])


def reviewed_state(plan: dict, messages=None) -> dict:
    """Return a complete, correctly sealed confirmation fixture for this plan."""
    history = list(messages or [])
    typed_plan = InsurancePlanCreate.model_validate(plan)
    for item in typed_plan.items:
        if item.annual_premium_budget is None:
            item.annual_premium_budget = Decimal('1000.00')
    budget = str(max(sum((item.annual_premium_budget for item in typed_plan.items), Decimal('0')), Decimal('1')))
    fact_quote = f'离线测试数据：我为本方案被保险人，年预算{budget}元。'
    history.append(HumanMessage(fact_quote, id='fixture-confirmed-user-facts'))
    draft = {**typed_plan.model_dump(mode="json"), "_draft_id": plan["_draft_id"]}
    request = ResearchRequest(
        requirements="按已确认需求生成离线测试保险方案",
        purpose="recommendation",
        categories=list(dict.fromkeys(item.category for item in typed_plan.items)),
        product_ids=[item.product_id for item in typed_plan.items],
        insured_subject_id='self', fact_updates=grounded_fact_updates(fact_quote, budget),
    )
    case = build_user_case({"messages": history}, request)
    products, sources, findings = [], {}, []
    for index, item in enumerate(typed_plan.items, start=1):
        source_id = f"ref-{index}"
        products.append({
            "id": item.product_id, "name": item.product_name,
            "category": item.category, "status": "active",
        })
        sources[source_id] = source_snapshot(fixture_clause_chunk(
            product_id=item.product_id, clause_name=f"fixture-{item.product_id}.pdf",
            section_path=["测试保障条款"],
            content=f"{item.product_name}为{item.category}类产品；本段仅为离线测试条款。",
        ))
        findings.append(EvidenceFinding(
            product_id=item.product_id, statement="产品险种由测试原文支持。", source_ids=[source_id],
            quotes=[{'source_id': source_id, 'quote': sources[source_id]['content']}],
        ))
    findings = validate_findings(findings, sources)
    refs = [ProductEvidence(product_id=finding.product_id, source_ids=finding.source_ids,
                            claim_ids=[finding.claim_id]) for finding in findings]
    evidence = EvidenceBundle(
        case_version=case.version, evidence_version="fixture-evidence-v1",
        products=products, sources=sources,
        result=ResearchResult(status="ready", summary="已取得测试原文证据。", findings=findings),
    )
    proposal = PlanProposal(
        case_version=case.version, evidence_version=evidence.evidence_version,
        plan=typed_plan, evidence_refs=refs,
    )
    report = supported_review_report({'evidence': evidence.model_dump(mode='json'),
                                      'proposal': proposal.model_dump(mode='json')})
    return {
        "messages": history, "pending_plan": draft,
        "case_facts": case.facts.model_dump(mode='json'),
        "user_case": case.model_dump(mode="json"),
        "evidence_bundle": evidence.model_dump(mode="json"),
        "plan_proposal": proposal.model_dump(mode="json"),
        "review_report": report.model_dump(mode="json"),
        "review_approval": review_approval(case, evidence, proposal, draft, report),
    }
