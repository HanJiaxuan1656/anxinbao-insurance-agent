from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.pagination import paginate_rows
from app.common.schemas import PaginationParams
from app.modules.auth.models import User
from app.modules.policy.coverage import as_utc
from app.modules.policy.models import Policy
from app.modules.product.models import Product

from .agent_schemas import AgentClaimRead, AgentClaimUpdate
from .models import Claim
from .schemas import ClaimRead


class ClaimRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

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

    async def find_by_request(self, user_id: int, request_id: UUID) -> Claim | None:
        return await self.session.scalar(
            select(Claim).where(Claim.user_id == user_id, Claim.client_request_id == request_id)
        )

    async def find_by_idempotency(
        self, thread_id: UUID, draft_id: UUID
    ) -> tuple[Claim, Policy | None, Product | None] | None:
        row = (
            await self.session.execute(
                select(Claim, Policy, Product)
                .outerjoin(Policy, Policy.id == Claim.policy_id)
                .outerjoin(Product, Product.id == Claim.product_id)
                .where(Claim.thread_id == thread_id, Claim.draft_id == draft_id)
            )
        ).first()
        if row is None:
            return None
        return row[0], row[1], row[2]

    async def list_by_user(self, user_id: int) -> list[ClaimRead]:
        rows = (
            await self.session.execute(
                select(Claim, Policy, Product)
                .outerjoin(Policy, Policy.id == Claim.policy_id)
                .outerjoin(Product, Product.id == Claim.product_id)
                .where(Claim.user_id == user_id)
                .order_by(Claim.submitted_at.desc(), Claim.updated_at.desc())
            )
        ).all()
        return [self._to_read(claim, policy, product) for claim, policy, product in rows]

    async def list_by_user_paged(
        self, user_id: int, pagination: PaginationParams
    ) -> tuple[list[ClaimRead], int]:
        statement = (
            select(Claim, Policy, Product)
            .outerjoin(Policy, Policy.id == Claim.policy_id)
            .outerjoin(Product, Product.id == Claim.product_id)
            .where(Claim.user_id == user_id)
            .order_by(Claim.submitted_at.desc(), Claim.updated_at.desc())
        )
        rows, total = await paginate_rows(self.session, statement, pagination)
        return [self._to_read(claim, policy, product) for claim, policy, product in rows], total

    async def find_owned(self, user_id: int, claim_id: UUID) -> ClaimRead | None:
        row = (
            await self.session.execute(
                select(Claim, Policy, Product)
                .outerjoin(Policy, Policy.id == Claim.policy_id)
                .outerjoin(Product, Product.id == Claim.product_id)
                .where(Claim.id == claim_id, Claim.user_id == user_id)
            )
        ).first()
        if row is None:
            return None
        claim, policy, product = row
        return self._to_read(claim, policy, product)

    async def create_for_policy(
        self,
        *,
        user_id: int,
        policy: Policy,
        product: Product,
        amount: Decimal | None,
        description: str,
        incident_at: datetime | None = None,
        client_request_id: UUID | None = None,
        request_fingerprint: str | None = None,
        thread_id: UUID | None = None,
        draft_id: UUID | None = None,
    ) -> ClaimRead:
        now = datetime.now(timezone.utc)
        claim = Claim(
            id=uuid4(),
            user_id=user_id,
            client_request_id=client_request_id,
            request_fingerprint=request_fingerprint,
            thread_id=thread_id,
            draft_id=draft_id,
            policy_id=policy.id,
            product_id=product.id,
            claim_number=f"CLM-{now:%Y%m%d}-{uuid4().hex[:8].upper()}",
            claim_type=product.category,
            requested_amount=amount,
            description=description,
            incident_at=as_utc(incident_at) if incident_at else None,
            status="submitted",
            submitted_at=now,
            updated_at=now,
        )
        self.session.add(claim)
        await self.session.flush()
        return self._to_read(claim, policy, product)

    async def list_all(self, status: str | None = None) -> list[AgentClaimRead]:
        """后台审核侧查询：跨用户返回全部理赔记录，可按状态筛选。"""
        statement = (
            select(Claim, Policy, Product, User)
            .outerjoin(Policy, Policy.id == Claim.policy_id)
            .outerjoin(Product, Product.id == Claim.product_id)
            .outerjoin(User, User.id == Claim.user_id)
        )
        if status is not None:
            statement = statement.where(Claim.status == status)
        statement = statement.order_by(Claim.submitted_at.desc(), Claim.id.desc())
        rows = (await self.session.execute(statement)).all()
        return [
            AgentClaimRead.from_parts(claim, policy, product, user)
            for claim, policy, product, user in rows
        ]

    async def list_all_paged(
        self, pagination: PaginationParams, status: str | None = None
    ) -> tuple[list[AgentClaimRead], int]:
        """后台审核侧分页查询：跨用户返回全部理赔记录，可按状态筛选。"""
        statement = (
            select(Claim, Policy, Product, User)
            .outerjoin(Policy, Policy.id == Claim.policy_id)
            .outerjoin(Product, Product.id == Claim.product_id)
            .outerjoin(User, User.id == Claim.user_id)
        )
        if status is not None:
            statement = statement.where(Claim.status == status)
        statement = statement.order_by(Claim.submitted_at.desc(), Claim.id.desc())
        rows, total = await paginate_rows(self.session, statement, pagination)
        return [
            AgentClaimRead.from_parts(claim, policy, product, user)
            for claim, policy, product, user in rows
        ], total

    async def update_review_if_current(
        self, claim: Claim, data: AgentClaimUpdate, now: datetime, approved_amount: Decimal | None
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

    async def find_any_with_relations(
        self, claim_id: UUID
    ) -> tuple[Claim, Policy | None, Product | None, User | None] | None:
        row = (
            await self.session.execute(
                select(Claim, Policy, Product, User)
                .outerjoin(Policy, Policy.id == Claim.policy_id)
                .outerjoin(Product, Product.id == Claim.product_id)
                .outerjoin(User, User.id == Claim.user_id)
                .where(Claim.id == claim_id)
            )
        ).first()
        if row is None:
            return None
        return row[0], row[1], row[2], row[3]
