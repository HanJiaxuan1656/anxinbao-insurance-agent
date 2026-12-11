from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.policy.models import Policy
from app.modules.product.models import Product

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
            amount=claim.amount,
            description=claim.description,
            status=claim.status,
            submitted_at=claim.submitted_at,
            updated_at=claim.updated_at,
        )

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
    ) -> ClaimRead:
        now = datetime.now(timezone.utc)
        claim = Claim(
            id=uuid4(),
            user_id=user_id,
            policy_id=policy.id,
            product_id=product.id,
            claim_number=f"CLM-{now:%Y%m%d}-{uuid4().hex[:8].upper()}",
            claim_type=product.category,
            amount=amount,
            description=description,
            status="submitted",
            submitted_at=now,
            updated_at=now,
        )
        self.session.add(claim)
        await self.session.flush()
        return self._to_read(claim, policy, product)
