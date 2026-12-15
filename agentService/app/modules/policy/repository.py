import re
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.pagination import paginate_rows
from app.common.schemas import PaginationParams
from app.modules.insurance_plan.models import InsurancePlan, InsurancePlanItem
from app.modules.product.models import Product

from .coverage import current_status
from .models import Policy
from .schemas import PolicyRead
from .snapshot import readable_snapshot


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

    _INSURED_PROFILE_KEYS = (
        "insured_name",
        "name",
        "holder_name",
        "insured_for",
        "relation",
        "relationship",
        "关系",
        "被保人",
        "被保险人",
        "投保对象",
        "对象",
    )
    _ACTION_HINT_SUFFIX_RE = re.compile(
        r"[（(][^）)]*(?:确认|待确认|投保)[^）)]*[）)]$"
    )

    @classmethod
    def _clean_profile_name(cls, raw: Any) -> str | None:
        if not isinstance(raw, str):
            return None
        cleaned = cls._ACTION_HINT_SUFFIX_RE.sub("", raw.strip()).strip()
        return cleaned[:80] if cleaned else None

    @classmethod
    def _extract_profile_name(cls, profile: Any) -> str | None:
        if not isinstance(profile, dict) or not profile:
            return None
        for key in cls._INSURED_PROFILE_KEYS:
            value = cls._clean_profile_name(profile.get(key))
            if value:
                return value
        return "本人"

    @classmethod
    def _extract_holder_name(cls, profile: Any) -> str | None:
        if not isinstance(profile, dict):
            return None
        return cls._clean_profile_name(profile.get("holder_name"))

    async def _display_legacy_profiles(self, user_id: int, policies: list[PolicyRead]) -> None:
        """仅为已有的旧保单补充展示信息，不修改数据库或生成交易记录。"""
        missing = {
            policy.application_no: policy for policy in policies
            if policy.application_no and policy.application_no.startswith("APP-")
            and not policy.application_no.startswith("APP-ORD-")
            and not (policy.policy_snapshot or {}).get("insured_profile")
        }
        if not missing:
            return
        rows = await self.session.execute(
            select(InsurancePlanItem.id, InsurancePlanItem.product_id, InsurancePlan.insured_profile)
            .join(InsurancePlan, InsurancePlan.id == InsurancePlanItem.plan_id)
            .where(InsurancePlan.user_id == user_id, InsurancePlanItem.status == "insured")
        )
        for item_id, product_id, profile in rows:
            policy = missing.get(f"APP-{item_id.hex[:16].upper()}")
            if not policy or policy.product_id != product_id or not isinstance(profile, dict) or not profile:
                continue
            policy.insured_name = policy.insured_name or self._extract_profile_name(profile)
            policy.holder_name = policy.holder_name or self._extract_holder_name(profile)
            policy.policy_snapshot = {**(policy.policy_snapshot or {}), "insured_profile": profile}

    async def list_by_user(self, user_id: int) -> list[PolicyRead]:
        rows = (
            await self.session.execute(
                select(Policy, Product)
                .join(Product, Product.id == Policy.product_id)
                .where(Policy.user_id == user_id)
                .order_by(Policy.effective_at.desc(), Policy.created_at.desc())
            )
        ).all()
        policies = [self._to_read(policy, product) for policy, product in rows]
        await self._display_legacy_profiles(user_id, policies)
        return policies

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
        policies = [self._to_read(policy, product) for policy, product in rows]
        await self._display_legacy_profiles(user_id, policies)
        return policies, total

    async def find_owned(self, user_id: int, policy_id: UUID) -> PolicyRead | None:
        row = await self.find_owned_orm(user_id, policy_id)
        if row is None:
            return None
        policy = self._to_read(*row)
        await self._display_legacy_profiles(user_id, [policy])
        return policy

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
