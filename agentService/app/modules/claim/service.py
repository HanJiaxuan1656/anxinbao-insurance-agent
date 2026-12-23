from collections.abc import Iterable
import hashlib
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.schemas import PageResult, PaginationParams
from app.core.exceptions import ApplicationError
from app.infra.database import db_transaction
from app.modules.audit.schemas import AgentOperator
from app.modules.audit.service import AgentAuditService
from app.modules.policy.coverage import as_utc, can_report
from app.modules.policy.models import Policy
from app.modules.policy.service import PolicyNotFoundError, PolicyService
from app.modules.product.models import Product
from app.modules.product.service import ProductService

from .agent_schemas import (
    CLAIM_ALLOWED_TRANSITIONS,
    CLAIM_STATUS_LABELS,
    AgentClaimRead,
    AgentClaimUpdate,
)
from .models import Claim
from .repository import ClaimRepository
from .schemas import ClaimCreate, ClaimDraft, ClaimRead, DirectClaimCreate


class UserSummaryLookup(Protocol):
    """按用户主键集合读取基础用户摘要的只读端口。"""

    async def find_users_by_ids(self, user_ids: Iterable[int]) -> dict[int, Any]: ...


class ClaimNotFoundError(ApplicationError):
    status_code = 404
    code = "CLAIM_NOT_FOUND"
    message = "理赔记录不存在或不属于当前用户"


class PolicyNotClaimableError(ApplicationError):
    status_code = 409
    code = "POLICY_NOT_CLAIMABLE"
    message = "请核对保单状态及出险时间。已到期保单仅可补报保障期内的事故，须填写出险时间"


class ClaimConflictError(ApplicationError):
    status_code = 409
    code = "CLAIM_CONFLICT"
    message = "该会话草稿已绑定其他用户的理赔申请"


class ClaimRequestConflictError(ApplicationError):
    status_code = 409
    code = "CLAIM_REQUEST_CONFLICT"
    message = "本次报案已提交，内容与原申请不同，请先核对理赔记录"


class AgentClaimNotFoundError(ApplicationError):
    status_code = 404
    code = "AGENT_CLAIM_NOT_FOUND"
    message = "理赔案件不存在"


class ClaimStatusTransitionError(ApplicationError):
    status_code = 409
    code = "INVALID_CLAIM_TRANSITION"
    message = "当前理赔状态不支持变更为目标状态"


class ClaimReviewConflictError(ApplicationError):
    status_code = 409
    code = "CLAIM_REVIEW_CONFLICT"
    message = "该案件已被其他审核操作更新，请刷新后核对最新结果"


class ClaimAmountRequiredError(ApplicationError):
    status_code = 422
    code = "CLAIM_AMOUNT_REQUIRED"
    message = "审核通过或完成赔付时必须明确理赔核定金额"


class ClaimAmountMismatchError(ApplicationError):
    status_code = 422
    code = "CLAIM_AMOUNT_MISMATCH"
    message = "赔付金额必须与已核定金额一致，请先重新审核"


def _request_fingerprint(data: ClaimCreate) -> str:
    """对话和个人中心共用报案内容口径，保持原客户端请求指纹格式。"""
    fields = [
        str(data.policy_id), data.description,
        format(data.amount, ".2f") if data.amount is not None else None,
        as_utc(data.incident_at).isoformat() if data.incident_at else None,
    ]
    return hashlib.sha256(json.dumps(fields).encode()).hexdigest()


class ClaimService:
    def __init__(
        self,
        session: AsyncSession,
        *,
        policy_service: PolicyService | None = None,
        user_lookup: UserSummaryLookup | None = None,
        audit_service: AgentAuditService | None = None,
        product_service: ProductService | None = None,
    ) -> None:
        self.session = session
        self.repository = ClaimRepository(session)
        self.policy_service = policy_service or PolicyService(session)
        self.product_service = product_service or ProductService(session)
        self.user_lookup = user_lookup
        self.audit_service = audit_service or AgentAuditService(session)

    @staticmethod
    def _to_read(
        claim: Claim,
        policy: Policy | None,
        product: Product | None,
    ) -> ClaimRead:
        return ClaimRead(
            id=claim.id,
            policy_id=claim.policy_id,
            policy_number=policy.policy_number if policy else None,
            product_id=claim.product_id,
            product_name=product.name if product else None,
            insurer=product.insurer if product else None,
            claim_number=claim.claim_number,
            claim_type=claim.claim_type,
            requested_amount=claim.requested_amount,
            approved_amount=claim.approved_amount,
            amount=claim.amount,
            incident_at=as_utc(claim.incident_at) if claim.incident_at else None,
            description=claim.description,
            status=claim.status,
            review_note=claim.review_note,
            submitted_at=claim.submitted_at,
            reviewed_at=claim.reviewed_at,
            updated_at=claim.updated_at,
        )

    async def _hydrate_claims(self, claims: list[Claim]) -> list[ClaimRead]:
        if not claims:
            return []
        policies = await self.policy_service.list_by_ids(
            [c.policy_id for c in claims if c.policy_id is not None]
        )
        products_list = await self.product_service.list_by_ids(
            list({c.product_id for c in claims if c.product_id is not None})
        )
        products = {p.id: p for p in products_list}
        return [
            self._to_read(
                claim,
                policies.get(claim.policy_id) if claim.policy_id else None,
                products.get(claim.product_id) if claim.product_id else None,
            )
            for claim in claims
        ]

    async def _hydrate_agent_claims(self, claims: list[Claim]) -> list[AgentClaimRead]:
        if not claims:
            return []
        policies = await self.policy_service.list_by_ids(
            [c.policy_id for c in claims if c.policy_id is not None]
        )
        products_list = await self.product_service.list_by_ids(
            list({c.product_id for c in claims if c.product_id is not None})
        )
        products = {p.id: p for p in products_list}
        users = (
            await self.user_lookup.find_users_by_ids([c.user_id for c in claims])
            if self.user_lookup is not None
            else {}
        )
        return [
            AgentClaimRead.from_parts(
                claim,
                policies.get(claim.policy_id) if claim.policy_id else None,
                products.get(claim.product_id) if claim.product_id else None,
                users.get(claim.user_id),
            )
            for claim in claims
        ]

    async def list_claims(self, user_id: int) -> list[ClaimRead]:
        claims = await self.repository.list_by_user(user_id)
        return await self._hydrate_claims(claims)

    async def list_claims_paged(
        self, user_id: int, pagination: PaginationParams
    ) -> PageResult[ClaimRead]:
        claims, total = await self.repository.list_by_user_paged(user_id, pagination)
        items = await self._hydrate_claims(claims)
        return PageResult(
            items=items,
            page=pagination.page,
            page_size=pagination.page_size,
            total=total,
        )

    async def get_claim(self, user_id: int, claim_id: UUID) -> ClaimRead:
        claim = await self.repository.find_owned(user_id, claim_id)
        if claim is None:
            raise ClaimNotFoundError
        return (await self._hydrate_claims([claim]))[0]

    async def validate_claim_draft(
        self, user_id: int, data: ClaimCreate
    ) -> ClaimDraft:
        """校验对话理赔草稿对应的保单归属与保障状态，并补齐真实保单展示信息。"""
        owned = await self.policy_service.get_owned_policy_with_product(
            user_id, data.policy_id
        )
        if owned is None:
            raise PolicyNotFoundError
        policy, product = owned
        if not can_report(policy, data.incident_at):
            raise PolicyNotClaimableError
        return ClaimDraft(
            policy_id=policy.id,
            amount=data.amount,
            description=data.description,
            incident_at=data.incident_at,
            policy_number=policy.policy_number,
            product_name=product.name,
            insurer=product.insurer,
            claim_type=product.category,
        )

    async def create_claim(self, user_id: int, data: DirectClaimCreate) -> ClaimRead:
        fingerprint = _request_fingerprint(data)

        async def replay() -> ClaimRead | None:
            existing = await self.repository.find_by_request(
                user_id, data.client_request_id
            )
            if existing is None:
                return None
            if existing.request_fingerprint != fingerprint:
                raise ClaimRequestConflictError
            return await self.get_claim(user_id, existing.id)

        try:
            async with db_transaction(self.session):
                if existing := await replay():
                    return existing
                owned = await self.policy_service.get_owned_policy_with_product(
                    user_id, data.policy_id
                )
                if owned is None:
                    raise PolicyNotFoundError
                policy, product = owned
                if not can_report(policy, data.incident_at):
                    raise PolicyNotClaimableError
                claim = await self.repository.create_claim_record(
                    user_id=user_id,
                    policy_id=policy.id,
                    product_id=product.id,
                    claim_type=product.category,
                    amount=data.amount,
                    description=data.description,
                    incident_at=data.incident_at,
                    client_request_id=data.client_request_id,
                    request_fingerprint=fingerprint,
                )
                return self._to_read(claim, policy, product)
        except IntegrityError:
            if existing := await replay():
                return existing
            raise

    async def create_or_get_claim_from_draft(
        self,
        *,
        user_id: int,
        thread_id: UUID,
        draft_id: UUID,
        data: ClaimCreate,
    ) -> ClaimRead:
        """按 (thread_id, draft_id) 幂等创建对话报案理赔单。"""
        fingerprint = _request_fingerprint(data)

        async def replay() -> ClaimRead | None:
            existing = await self.repository.find_by_idempotency(thread_id, draft_id)
            if existing is None:
                return None
            if existing.user_id != user_id:
                raise ClaimConflictError
            if existing.request_fingerprint is None:
                # 历史草稿未存指纹。审核会改变核定金额，不能比较兼容展示字段 amount。
                matches = (
                    existing.policy_id == data.policy_id
                    and existing.requested_amount == data.amount
                    and existing.description == data.description
                    and (as_utc(existing.incident_at) if existing.incident_at else None) == data.incident_at
                )
            else:
                matches = existing.request_fingerprint == fingerprint
            if not matches:
                raise ClaimRequestConflictError
            return (await self._hydrate_claims([existing]))[0]

        if existing := await replay():
            return existing

        owned = await self.policy_service.get_owned_policy_with_product(
            user_id, data.policy_id
        )
        if owned is None:
            raise PolicyNotFoundError
        policy, product = owned
        if not can_report(policy, data.incident_at):
            raise PolicyNotClaimableError

        try:
            async with db_transaction(self.session):
                claim = await self.repository.create_claim_record(
                    user_id=user_id,
                    policy_id=policy.id,
                    product_id=product.id,
                    claim_type=product.category,
                    amount=data.amount,
                    description=data.description,
                    incident_at=data.incident_at,
                    thread_id=thread_id,
                    draft_id=draft_id,
                    request_fingerprint=fingerprint,
                )
                return self._to_read(claim, policy, product)
        except IntegrityError:
            if existing := await replay():
                return existing
            raise

    async def list_all_claims(
        self, status: str | None = None
    ) -> list[AgentClaimRead]:
        claims = await self.repository.list_all(status)
        return await self._hydrate_agent_claims(claims)

    async def list_all_claims_paged(
        self, pagination: PaginationParams, status: str | None = None
    ) -> PageResult[AgentClaimRead]:
        claims, total = await self.repository.list_all_paged(pagination, status)
        items = await self._hydrate_agent_claims(claims)
        return PageResult(
            items=items,
            page=pagination.page,
            page_size=pagination.page_size,
            total=total,
        )

    async def update_claim(
        self,
        claim_id: UUID,
        data: AgentClaimUpdate,
        *,
        operator: AgentOperator | None = None,
    ) -> AgentClaimRead:
        claim = await self.repository.find_any_by_id(claim_id)
        if claim is None:
            raise AgentClaimNotFoundError

        if data.expected_updated_at != claim.updated_at:
            raise ClaimReviewConflictError

        allowed = CLAIM_ALLOWED_TRANSITIONS.get(claim.status, frozenset())
        if data.status not in allowed:
            current_label = CLAIM_STATUS_LABELS.get(claim.status, claim.status)
            target_label = CLAIM_STATUS_LABELS.get(data.status, data.status)
            if claim.status == "paid":
                raise ClaimStatusTransitionError("已赔付案件为终态，不可再变更状态")
            raise ClaimStatusTransitionError(
                f"当前状态「{current_label}」不允许变更为「{target_label}」"
            )

        approved_amount = None
        if data.status == "approved":
            if data.approved_amount is None:
                raise ClaimAmountRequiredError
            approved_amount = data.approved_amount
        elif data.status == "paid":
            approved_amount = claim.approved_amount
            if approved_amount is None:
                raise ClaimAmountRequiredError
            if data.approved_amount is not None and data.approved_amount != approved_amount:
                raise ClaimAmountMismatchError

        before_state = {
            "status": claim.status,
            "approved_amount": str(claim.approved_amount) if claim.approved_amount is not None else None,
            "review_note": claim.review_note,
        }
        previous = claim.updated_at
        if previous.tzinfo is None:
            previous = previous.replace(tzinfo=timezone.utc)
        now = max(datetime.now(timezone.utc), previous + timedelta(microseconds=1))
        async with db_transaction(self.session):
            updated = await self.repository.update_review_if_current(
                claim, data, now, approved_amount
            )
            if updated is None:
                raise ClaimReviewConflictError
            await self.audit_service.record(
                entity_type="claim",
                entity_id=updated.id,
                action="review_claim",
                operator=operator or AgentOperator(),
                before_state=before_state,
                after_state={
                    "status": updated.status,
                    "approved_amount": str(updated.approved_amount) if updated.approved_amount is not None else None,
                    "review_note": updated.review_note,
                },
                note=data.review_note,
            )
            return (await self._hydrate_agent_claims([updated]))[0]
