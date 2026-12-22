from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.pagination import LEGACY_LIST_LIMIT, paginate_scalars
from app.common.schemas import PaginationParams

from .agent_schemas import AgentClaimUpdate
from .models import Claim


class ClaimRepository:
    """理赔记录单表仓储，不直接 JOIN 其他业务模块表。"""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def find_by_request(self, user_id: int, request_id: UUID) -> Claim | None:
        return await self.session.scalar(
            select(Claim).where(
                Claim.user_id == user_id, Claim.client_request_id == request_id
            )
        )

    async def find_by_idempotency(
        self, thread_id: UUID, draft_id: UUID
    ) -> Claim | None:
        return await self.session.scalar(
            select(Claim).where(
                Claim.thread_id == thread_id, Claim.draft_id == draft_id
            )
        )

    async def list_by_user(self, user_id: int) -> list[Claim]:
        rows = await self.session.scalars(
            select(Claim)
            .where(Claim.user_id == user_id)
            .order_by(Claim.submitted_at.desc(), Claim.updated_at.desc(), Claim.id.desc())
            .limit(LEGACY_LIST_LIMIT)
        )
        return list(rows.all())

    async def list_by_user_paged(
        self, user_id: int, pagination: PaginationParams
    ) -> tuple[list[Claim], int]:
        statement = (
            select(Claim)
            .where(Claim.user_id == user_id)
            .order_by(Claim.submitted_at.desc(), Claim.updated_at.desc(), Claim.id.desc())
        )
        return await paginate_scalars(self.session, statement, pagination)

    async def find_owned(self, user_id: int, claim_id: UUID) -> Claim | None:
        return await self.session.scalar(
            select(Claim).where(Claim.id == claim_id, Claim.user_id == user_id)
        )

    async def find_any_by_id(self, claim_id: UUID) -> Claim | None:
        return await self.session.scalar(
            select(Claim).where(Claim.id == claim_id)
        )

    async def create_claim_record(
        self,
        *,
        user_id: int,
        policy_id: UUID,
        product_id: int,
        claim_type: str,
        amount: Decimal | None,
        description: str,
        incident_at: datetime | None = None,
        client_request_id: UUID | None = None,
        request_fingerprint: str | None = None,
        thread_id: UUID | None = None,
        draft_id: UUID | None = None,
    ) -> Claim:
        now = datetime.now(timezone.utc)
        claim = Claim(
            id=uuid4(),
            user_id=user_id,
            client_request_id=client_request_id,
            request_fingerprint=request_fingerprint,
            thread_id=thread_id,
            draft_id=draft_id,
            policy_id=policy_id,
            product_id=product_id,
            claim_number=f"CLM-{now:%Y%m%d}-{uuid4().hex[:8].upper()}",
            claim_type=claim_type,
            requested_amount=amount,
            description=description,
            incident_at=(
                incident_at.replace(tzinfo=timezone.utc)
                if incident_at.tzinfo is None
                else incident_at.astimezone(timezone.utc)
            )
            if incident_at
            else None,
            status="submitted",
            submitted_at=now,
            updated_at=now,
        )
        self.session.add(claim)
        await self.session.flush()
        return claim

    async def list_all(self, status: str | None = None) -> list[Claim]:
        statement = select(Claim)
        if status is not None:
            statement = statement.where(Claim.status == status)
        statement = statement.order_by(Claim.submitted_at.desc(), Claim.id.desc()).limit(
            LEGACY_LIST_LIMIT
        )
        rows = await self.session.scalars(statement)
        return list(rows.all())

    async def list_all_paged(
        self, pagination: PaginationParams, status: str | None = None
    ) -> tuple[list[Claim], int]:
        statement = select(Claim)
        if status is not None:
            statement = statement.where(Claim.status == status)
        statement = statement.order_by(Claim.submitted_at.desc(), Claim.id.desc())
        return await paginate_scalars(self.session, statement, pagination)

    async def update_review_if_current(
        self,
        claim: Claim,
        data: AgentClaimUpdate,
        now: datetime,
        approved_amount: Decimal | None,
    ) -> Claim | None:
        """状态校验和写入之间若另有审核提交，不覆盖对方的金额、备注或终态。"""
        statement = (
            update(Claim)
            .where(
                Claim.id == claim.id,
                Claim.status == claim.status,
                Claim.updated_at == claim.updated_at,
            )
            .values(
                status=data.status,
                approved_amount=approved_amount,
                review_note=data.review_note,
                reviewed_at=now,
                updated_at=now,
            )
            .returning(Claim)
            .execution_options(synchronize_session=False, populate_existing=True)
        )
        return await self.session.scalar(statement)
