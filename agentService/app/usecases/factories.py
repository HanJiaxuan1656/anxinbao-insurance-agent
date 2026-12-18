"""跨模块应用服务的统一装配工厂，确保 modules/* 保持单向解耦。"""

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.auth.service import AuthService
from app.modules.claim.service import ClaimService
from app.modules.insurance_plan.service import InsurancePlanService
from app.modules.order.repository import OrderRepository
from app.modules.policy.service import PolicyService


def build_insurance_plan_service(session: AsyncSession) -> InsurancePlanService:
    """装配带待支付订单占用检查的方案服务。"""
    return InsurancePlanService(
        session, pending_order_lookup=OrderRepository(session)
    )


def build_policy_service(session: AsyncSession) -> PolicyService:
    """装配带历史方案画像回填能力的保单服务。"""
    return PolicyService(
        session, legacy_profile_lookup=InsurancePlanService(session)
    )


def build_claim_service(session: AsyncSession) -> ClaimService:
    """装配带保单、用户信息及审计能力的理赔服务。"""
    return ClaimService(
        session,
        policy_service=build_policy_service(session),
        user_lookup=AuthService(session),
    )
