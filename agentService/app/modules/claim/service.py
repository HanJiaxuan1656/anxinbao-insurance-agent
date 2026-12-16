import hashlib
import json
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.schemas import PageResult, PaginationParams
from app.core.exceptions import ApplicationError
from app.modules.policy.coverage import can_report
from app.modules.policy.repository import PolicyRepository
from app.modules.policy.service import PolicyNotFoundError

from .agent_schemas import (
    CLAIM_ALLOWED_TRANSITIONS,
    CLAIM_STATUS_LABELS,
    AgentClaimRead,
    AgentClaimUpdate,
)
from .repository import ClaimRepository
from .schemas import ClaimCreate, ClaimDraft, ClaimRead, DirectClaimCreate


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


class ClaimService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repository = ClaimRepository(session)
        self.policy_repository = PolicyRepository(session)

    async def list_claims(self, user_id: int) -> list[ClaimRead]:
        return await self.repository.list_by_user(user_id)

    async def list_claims_paged(
        self, user_id: int, pagination: PaginationParams
    ) -> PageResult[ClaimRead]:
        claims, total = await self.repository.list_by_user_paged(user_id, pagination)
        return PageResult(
            items=claims,
            page=pagination.page,
            page_size=pagination.page_size,
            total=total,
        )

    async def get_claim(self, user_id: int, claim_id: UUID) -> ClaimRead:
        claim = await self.repository.find_owned(user_id, claim_id)
        if claim is None:
            raise ClaimNotFoundError
        return claim

    async def validate_claim_draft(
        self, user_id: int, data: ClaimCreate
    ) -> ClaimDraft:
        """校验对话理赔草稿对应的保单归属与保障状态，并补齐真实保单展示信息。"""
        owned = await self.policy_repository.find_owned_orm(user_id, data.policy_id)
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
        # 时间统一为 UTC，金额统一到分，避免等价的序列化形式导致误冲突。
        fields = [
            str(data.policy_id), data.description,
            format(data.amount, ".2f") if data.amount is not None else None,
            data.incident_at.astimezone(timezone.utc).isoformat() if data.incident_at else None,
        ]
        fingerprint = hashlib.sha256(json.dumps(fields).encode()).hexdigest()

        async def replay() -> ClaimRead | None:
            existing = await self.repository.find_by_request(user_id, data.client_request_id)
            if existing is None:
                return None
            if existing.request_fingerprint != fingerprint:
                raise ClaimRequestConflictError
            return await self.get_claim(user_id, existing.id)

        try:
            # 已受理的报案即使重试时保单已到期也应返回原案件。
            if existing := await replay():
                return existing
            owned = await self.policy_repository.find_owned_orm(user_id, data.policy_id)
            if owned is None:
                raise PolicyNotFoundError
            policy, product = owned
            if not can_report(policy, data.incident_at):
                raise PolicyNotClaimableError
            created = await self.repository.create_for_policy(
                user_id=user_id, policy=policy, product=product,
                amount=data.amount, description=data.description, incident_at=data.incident_at,
                client_request_id=data.client_request_id, request_fingerprint=fingerprint,
            )
            await self.session.commit()
            return created
        except IntegrityError:
            await self.session.rollback()
            if existing := await replay():
                return existing
            raise
        except BaseException:
            await self.session.rollback()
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
        existing = await self.repository.find_by_idempotency(thread_id, draft_id)
        if existing is not None:
            claim, policy, product = existing
            if claim.user_id != user_id:
                raise ClaimConflictError
            return self.repository._to_read(claim, policy, product)

        owned = await self.policy_repository.find_owned_orm(user_id, data.policy_id)
        if owned is None:
            raise PolicyNotFoundError
        policy, product = owned
        if not can_report(policy, data.incident_at):
            raise PolicyNotClaimableError

        try:
            created = await self.repository.create_for_policy(
                user_id=user_id,
                policy=policy,
                product=product,
                amount=data.amount,
                description=data.description,
                incident_at=data.incident_at,
                thread_id=thread_id,
                draft_id=draft_id,
            )
            await self.session.commit()
            return created
        except IntegrityError:
            await self.session.rollback()
            existing = await self.repository.find_by_idempotency(thread_id, draft_id)
            if existing is None:
                raise
            claim, existing_policy, existing_product = existing
            if claim.user_id != user_id:
                raise ClaimConflictError
            return self.repository._to_read(claim, existing_policy, existing_product)
        except BaseException:
            await self.session.rollback()
            raise

    async def list_all_claims(
        self, status: str | None = None
    ) -> list[AgentClaimRead]:
        return await self.repository.list_all(status)

    async def list_all_claims_paged(
        self, pagination: PaginationParams, status: str | None = None
    ) -> PageResult[AgentClaimRead]:
        claims, total = await self.repository.list_all_paged(pagination, status)
        return PageResult(
            items=claims,
            page=pagination.page,
            page_size=pagination.page_size,
            total=total,
        )

    async def update_claim(
        self, claim_id: UUID, data: AgentClaimUpdate
    ) -> AgentClaimRead:
        found = await self.repository.find_any_with_relations(claim_id)
        if found is None:
            raise AgentClaimNotFoundError
        claim, policy, product, user = found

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

        # 申请金额只作展示。退回重审时撤销旧核定，下一次通过必须重新核定。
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

        # 即使同一时刻连续审核、状态未变，也必须推进版本时间。
        previous = claim.updated_at
        if previous.tzinfo is None:
            previous = previous.replace(tzinfo=timezone.utc)
        now = max(datetime.now(timezone.utc), previous + timedelta(microseconds=1))
        try:
            updated = await self.repository.update_review_if_current(claim, data, now, approved_amount)
            if updated is None:
                raise ClaimReviewConflictError
            result = AgentClaimRead.from_parts(updated, policy, product, user)
            await self.session.commit()
        except BaseException:
            await self.session.rollback()
            raise
        return result
