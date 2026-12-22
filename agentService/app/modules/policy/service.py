from collections.abc import Iterable
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.common.schemas import PageResult, PaginationParams
from app.core.exceptions import ApplicationError
from app.modules.product.models import Product
from app.modules.product.service import ProductService

from .coverage import current_status
from .models import Policy
from .repository import PolicyRepository
from .schemas import PolicyRead
from .snapshot import apply_legacy_profiles, readable_snapshot


class LegacyProfileLookup(Protocol):
    """按用户读取历史已投保方案项画像的只读端口。"""

    async def list_insured_item_profiles(
        self, user_id: int
    ) -> list[tuple[UUID, int, Any]]: ...


class PolicyNotFoundError(ApplicationError):
    status_code = 404
    code = "POLICY_NOT_FOUND"
    message = "保单不存在或不属于当前用户"


class PolicyService:
    def __init__(
        self,
        session: AsyncSession,
        *,
        legacy_profile_lookup: LegacyProfileLookup | None = None,
        product_service: ProductService | None = None,
    ) -> None:
        self.session = session
        self.repository = PolicyRepository(session)
        self.product_service = product_service or ProductService(session)
        self.legacy_profile_lookup = legacy_profile_lookup

    @staticmethod
    def to_read(policy: Policy, product: Product | None) -> PolicyRead:
        return PolicyRead(
            id=policy.id,
            product_id=policy.product_id,
            product_name=product.name if product else "",
            category=product.category if product else "",
            insurer=product.insurer if product else "",
            image_url=product.image_url if product else None,
            clause_name=product.clause_name if product else "",
            policy_number=policy.policy_number,
            application_no=policy.application_no,
            status=current_status(policy),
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
            policy_snapshot=readable_snapshot(policy.policy_snapshot),
            coverage_snapshot=policy.coverage_snapshot,
            paid_at=policy.paid_at,
            issued_at=policy.issued_at,
            created_at=policy.created_at,
            updated_at=policy.updated_at,
        )

    async def _hydrate_policies(
        self, user_id: int, policies_orm: list[Policy]
    ) -> list[PolicyRead]:
        if not policies_orm:
            return []
        product_ids = list({p.product_id for p in policies_orm})
        products = await self.product_service.list_by_ids(product_ids)
        products_by_id = {p.id: p for p in products}
        reads = [
            self.to_read(policy, products_by_id.get(policy.product_id))
            for policy in policies_orm
        ]
        needs_legacy = any(
            policy.application_no
            and policy.application_no.startswith("APP-")
            and not policy.application_no.startswith("APP-ORD-")
            and not (policy.policy_snapshot or {}).get("insured_profile")
            for policy in reads
        )
        if needs_legacy and self.legacy_profile_lookup is not None:
            legacy_profiles = await self.legacy_profile_lookup.list_insured_item_profiles(
                user_id
            )
            apply_legacy_profiles(reads, legacy_profiles)
        return reads

    async def list_policies(self, user_id: int) -> list[PolicyRead]:
        policies_orm = await self.repository.list_by_user(user_id)
        return await self._hydrate_policies(user_id, policies_orm)

    async def list_policies_paged(
        self, user_id: int, pagination: PaginationParams
    ) -> PageResult[PolicyRead]:
        policies_orm, total = await self.repository.list_by_user_paged(
            user_id, pagination
        )
        items = await self._hydrate_policies(user_id, policies_orm)
        return PageResult(
            items=items,
            page=pagination.page,
            page_size=pagination.page_size,
            total=total,
        )

    async def get_policy(self, user_id: int, policy_id: UUID) -> PolicyRead:
        policy = await self.repository.find_owned(user_id, policy_id)
        if policy is None:
            raise PolicyNotFoundError
        return (await self._hydrate_policies(user_id, [policy]))[0]

    async def get_owned_policy_with_product(
        self, user_id: int, policy_id: UUID
    ) -> tuple[Policy, Product] | None:
        policy = await self.repository.find_owned(user_id, policy_id)
        if policy is None:
            return None
        products = await self.product_service.list_by_ids([policy.product_id])
        if not products:
            return None
        return policy, products[0]

    async def list_by_ids(self, policy_ids: Iterable[UUID]) -> dict[UUID, Policy]:
        return await self.repository.find_by_ids(policy_ids)

    async def get_policy_by_application_no(
        self, user_id: int, application_no: str
    ) -> PolicyRead | None:
        policy = await self.repository.find_by_application_no(user_id, application_no)
        if policy is None:
            return None
        products = await self.product_service.list_by_ids([policy.product_id])
        product = products[0] if products else None
        return self.to_read(policy, product)

    async def issue_policy(
        self,
        *,
        policy_id: UUID,
        user_id: int,
        product: Product,
        policy_number: str,
        application_no: str,
        effective_at: datetime,
        expires_at: datetime | None,
        holder_name: str,
        insured_name: str,
        insured_id_no_masked: str,
        insured_phone: str,
        coverage_amount: Decimal,
        premium_amount: Decimal,
        beneficiary: dict[str, Any],
        policy_snapshot: dict[str, Any],
        coverage_snapshot: dict[str, Any],
        now: datetime,
    ) -> PolicyRead:
        policy_orm = Policy(
            id=policy_id,
            user_id=user_id,
            product_id=product.id,
            policy_number=policy_number,
            application_no=application_no,
            status="active",
            effective_at=effective_at,
            expires_at=expires_at,
            holder_name=holder_name,
            insured_name=insured_name,
            insured_id_no_masked=insured_id_no_masked,
            insured_phone=insured_phone,
            coverage_amount=coverage_amount,
            premium_amount=premium_amount,
            payment_frequency="annual",
            beneficiary=beneficiary,
            policy_snapshot=policy_snapshot,
            coverage_snapshot=coverage_snapshot,
            paid_at=now,
            issued_at=now,
        )
        await self.repository.create(policy_orm)
        return self.to_read(policy_orm, product)
