from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.pagination import paginate_rows
from app.common.schemas import PaginationParams
from app.modules.product.models import Product

from .models import Policy
from .schemas import PolicyRead


class PolicyRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    @staticmethod
    def _to_read(policy: Policy, product: Product) -> PolicyRead:
        return PolicyRead(
            id=policy.id,
            product_id=policy.product_id,
            product_name=product.name,
            category=product.category,
            insurer=product.insurer,
            image_url=product.image_url,
            clause_name=product.clause_name,
            policy_number=policy.policy_number,
            application_no=policy.application_no,
            status=policy.status,
            effective_at=policy.effective_at,
            expires_at=policy.expires_at,
            holder_name=policy.holder_name,
            insured_name=policy.insured_name,
            insured_id_no_masked=policy.insured_id_no_masked,
            insured_phone=policy.insured_phone,
            coverage_amount=policy.coverage_amount,
            premium_amount=policy.premium_amount,
            payment_frequency=policy.payment_frequency,
            beneficiary=policy.beneficiary,
            policy_snapshot=policy.policy_snapshot,
            coverage_snapshot=policy.coverage_snapshot,
            paid_at=policy.paid_at,
            issued_at=policy.issued_at,
            created_at=policy.created_at,
            updated_at=policy.updated_at,
        )

    async def list_by_user(self, user_id: int) -> list[PolicyRead]:
        rows = (
            await self.session.execute(
                select(Policy, Product)
                .join(Product, Product.id == Policy.product_id)
                .where(Policy.user_id == user_id)
                .order_by(Policy.effective_at.desc(), Policy.created_at.desc())
            )
        ).all()
        return [self._to_read(policy, product) for policy, product in rows]

    async def list_by_user_paged(
        self, user_id: int, pagination: PaginationParams
    ) -> tuple[list[PolicyRead], int]:
        statement = (
            select(Policy, Product)
            .join(Product, Product.id == Policy.product_id)
            .where(Policy.user_id == user_id)
            .order_by(Policy.effective_at.desc(), Policy.created_at.desc())
        )
        rows, total = await paginate_rows(self.session, statement, pagination)
        return [self._to_read(policy, product) for policy, product in rows], total

    async def find_owned(self, user_id: int, policy_id: UUID) -> PolicyRead | None:
        row = (
            await self.session.execute(
                select(Policy, Product)
                .join(Product, Product.id == Policy.product_id)
                .where(Policy.id == policy_id, Policy.user_id == user_id)
            )
        ).first()
        if row is None:
            return None
        policy, product = row
        return self._to_read(policy, product)

    async def find_owned_orm(self, user_id: int, policy_id: UUID) -> tuple[Policy, Product] | None:
        row = (
            await self.session.execute(
                select(Policy, Product)
                .join(Product, Product.id == Policy.product_id)
                .where(Policy.id == policy_id, Policy.user_id == user_id)
            )
        ).first()
        if row is None:
            return None
        return row[0], row[1]
