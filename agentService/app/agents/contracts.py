"""Typed, task-scoped handoffs; model output never grants write permission."""
from typing import Any, Literal, NotRequired
from typing_extensions import TypedDict
from pydantic import BaseModel, ConfigDict, Field, model_validator
from app.modules.insurance_plan.schemas import InsurancePlanCreate
from app.modules.product.schemas import ProductCategory
from app.agents.facts import FactLedger, FactUpdate
from app.agents.evidence import ClaimCheck, EvidenceQuote


class Contract(BaseModel):
    model_config = ConfigDict(extra='forbid')


class ResearchRequest(Contract):
    requirements: str = Field(min_length=1, max_length=3000)
    purpose: Literal['recommendation', 'question'] = 'recommendation'
    categories: list[ProductCategory] = Field(default_factory=list, max_length=4)
    product_ids: list[int] = Field(default_factory=list, max_length=8)
    questions: list[str] = Field(default_factory=list, max_length=8)
    insured_subject_id: str | None = Field(default=None, max_length=40)
    fact_updates: list[FactUpdate] = Field(default_factory=list, max_length=24)
    reuse_verified_sources: bool = False


class UserCase(Contract):
    version: str
    user_messages: list[str]
    dialogue: list[dict[str, str]]
    profile: dict[str, Any] = Field(default_factory=dict)
    prior_candidates: list[dict[str, Any]] = Field(default_factory=list)
    request: ResearchRequest
    facts: FactLedger = Field(default_factory=FactLedger)


class EvidenceFinding(Contract):
    product_id: int = Field(gt=0)
    statement: str = Field(min_length=1, max_length=1500)
    source_ids: list[str] = Field(min_length=1, max_length=10)
    claim_id: str = Field(default='', max_length=80)
    claim_type: Literal['coverage', 'exclusion', 'waiting_period', 'renewal', 'eligibility', 'other'] = 'other'
    quotes: list[EvidenceQuote] = Field(min_length=1, max_length=10)


class ResearchResult(Contract):
    status: Literal['ready', 'needs_info', 'evidence_gap']
    summary: str = Field(max_length=2000)
    findings: list[EvidenceFinding] = Field(default_factory=list, max_length=40)
    limitations: list[str] = Field(default_factory=list, max_length=20)
    questions: list[str] = Field(default_factory=list, max_length=8)


class EvidenceBundle(Contract):
    case_version: str
    evidence_version: str
    products: list[dict[str, Any]]
    sources: dict[str, dict[str, Any]]
    result: ResearchResult


class ProductEvidence(Contract):
    product_id: int = Field(gt=0)
    source_ids: list[str] = Field(min_length=1, max_length=10)
    claim_ids: list[str] = Field(min_length=1, max_length=40)


class PlanProposal(Contract):
    case_version: str
    evidence_version: str
    plan: InsurancePlanCreate
    evidence_refs: list[ProductEvidence] = Field(min_length=1, max_length=8)
    tradeoffs: list[str] = Field(default_factory=list, max_length=12)
    unresolved_questions: list[str] = Field(default_factory=list, max_length=8)


class ReviewIssue(Contract):
    code: str = Field(min_length=1, max_length=80)
    location: str = Field(min_length=1, max_length=120)
    message: str = Field(min_length=1, max_length=1500)
    repair_target: Literal['research', 'planner', 'user']
    source_ids: list[str] = Field(default_factory=list, max_length=10)


class ReviewReport(Contract):
    decision: Literal['PASS', 'RETURN', 'NEED_USER']
    issues: list[ReviewIssue] = Field(default_factory=list, max_length=20)
    summary: str = Field(max_length=2000)
    claim_checks: list[ClaimCheck] = Field(default_factory=list, max_length=40)

    @model_validator(mode='after')
    def consistent_decision(self):
        if self.decision == 'PASS' and self.issues:
            raise ValueError('通过复核时不得保留未解决问题')
        if self.decision != 'PASS' and not self.issues:
            raise ValueError('未通过时必须列出具体问题和修复责任方')
        needs_user = any(issue.repair_target == 'user' for issue in self.issues)
        if needs_user != (self.decision == 'NEED_USER'):
            raise ValueError('用户事实缺失必须返回 NEED_USER')
        return self


class CollaborationState(TypedDict):
    # Durable per-thread data; reset_collaboration deliberately preserves it.
    case_facts: NotRequired[dict[str, Any]]
    source_cache: NotRequired[dict[str, dict[str, Any]]]
    user_case: NotRequired[dict[str, Any] | None]
    evidence_bundle: NotRequired[dict[str, Any] | None]
    plan_proposal: NotRequired[dict[str, Any] | None]
    review_report: NotRequired[dict[str, Any] | None]
    review_approval: NotRequired[dict[str, Any] | None]
    review_attempts: NotRequired[int]
    research_attempts: NotRequired[int]
    collaboration_blocked: NotRequired[bool]
    repair_target: NotRequired[str | None]
