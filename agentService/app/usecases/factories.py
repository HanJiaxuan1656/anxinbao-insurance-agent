"""跨模块应用服务的统一装配工厂，确保 modules/* 保持单向解耦。"""

from typing import TYPE_CHECKING, Any

from sqlalchemy.ext.asyncio import AsyncSession

if TYPE_CHECKING:
    from langgraph.graph.state import CompiledStateGraph

    from app.modules.audit.service import AgentAuditService
    from app.modules.auth.service import AuthService
    from app.modules.chat.service import ChatService
    from app.modules.chat_thread.service import ChatThreadService
    from app.modules.claim.service import ClaimService
    from app.modules.human_ticket.service import HumanTicketService
    from app.modules.insurance_plan.service import InsurancePlanService
    from app.modules.policy.service import PolicyService
    from app.modules.pricing.service import PricingService
    from app.modules.product.service import ProductService
    from app.usecases.order_checkout import OrderCheckoutUseCase
    from app.usecases.profile_assets import ProfileAssetsUseCase
    from app.usecases.recommendation import CandidateRecommendationService


def build_audit_service(session: AsyncSession) -> "AgentAuditService":
    """装配客服/理赔操作审计服务。"""
    from app.modules.audit.service import AgentAuditService

    return AgentAuditService(session)


def build_auth_service(session: AsyncSession) -> "AuthService":
    """装配认证与用户账号服务。"""
    from app.modules.auth.service import AuthService

    return AuthService(session)


def build_product_service(session: AsyncSession) -> "ProductService":
    """装配产品目录服务。"""
    from app.modules.product.service import ProductService

    return ProductService(session)


def build_pricing_service(session: AsyncSession) -> "PricingService":
    """装配保费试算服务。"""
    from app.modules.pricing.service import PricingService

    return PricingService(session)


def build_insurance_plan_service(session: AsyncSession) -> "InsurancePlanService":
    """装配带待支付订单占用检查的方案服务。"""
    from app.modules.insurance_plan.service import InsurancePlanService
    from app.modules.order.repository import OrderRepository

    return InsurancePlanService(
        session,
        pending_order_lookup=OrderRepository(session),
        product_service=build_product_service(session),
        pricing_service=build_pricing_service(session),
    )


def build_policy_service(session: AsyncSession) -> "PolicyService":
    """装配带历史方案画像回填能力的保单服务。"""
    from app.modules.policy.service import PolicyService

    return PolicyService(
        session,
        legacy_profile_lookup=build_insurance_plan_service(session),
        product_service=build_product_service(session),
    )


def build_claim_service(session: AsyncSession) -> "ClaimService":
    """装配带保单、用户信息及审计能力的理赔服务。"""
    from app.modules.claim.service import ClaimService

    return ClaimService(
        session,
        policy_service=build_policy_service(session),
        user_lookup=build_auth_service(session),
        audit_service=build_audit_service(session),
        product_service=build_product_service(session),
    )


def build_human_ticket_service(session: AsyncSession) -> "HumanTicketService":
    """装配带工作台审计能力的人工工单服务。"""
    from app.modules.human_ticket.service import HumanTicketService

    return HumanTicketService(
        session,
        audit_service=build_audit_service(session),
    )


def build_candidate_recommendation_service(
    session: AsyncSession,
) -> "CandidateRecommendationService":
    """装配产品筛选与预算试算推荐用例。"""
    from app.usecases.recommendation import CandidateRecommendationService

    return CandidateRecommendationService(
        session,
        product_service=build_product_service(session),
        pricing_service=build_pricing_service(session),
    )


def build_order_checkout_usecase(session: AsyncSession) -> "OrderCheckoutUseCase":
    """装配投保建单、支付签发与取消释放的跨领域用例。"""
    from app.modules.insurance_plan.service import InsurancePlanService
    from app.modules.order.service import OrderService
    from app.modules.policy.service import PolicyService
    from app.usecases.order_checkout import OrderCheckoutUseCase

    order_service = OrderService(session)
    pricing_service = build_pricing_service(session)
    product_service = build_product_service(session)
    plan_service = InsurancePlanService(
        session,
        pending_order_lookup=order_service.repository,
        product_service=product_service,
        pricing_service=pricing_service,
    )
    policy_service = PolicyService(
        session,
        legacy_profile_lookup=plan_service,
        product_service=product_service,
    )
    return OrderCheckoutUseCase(
        session,
        order_service=order_service,
        pricing_service=pricing_service,
        plan_service=plan_service,
        policy_service=policy_service,
    )


def build_profile_assets_usecase(session: AsyncSession) -> "ProfileAssetsUseCase":
    """装配个人中心五类资产聚合统计用例。"""
    from app.usecases.profile_assets import ProfileAssetsUseCase

    return ProfileAssetsUseCase(session)


def build_chat_thread_service(
    session: AsyncSession,
    agent: "CompiledStateGraph | None" = None,
    *,
    checkpointer: Any = None,
) -> "ChatThreadService":
    """装配会话读写与历史记录服务（延迟引入以避免在模块初始化期拉起 agents 子图）。"""
    from app.modules.chat_thread.service import ChatThreadService

    return ChatThreadService(
        session=session,
        agent=agent,
        checkpointer=checkpointer,
    )


def build_chat_service(agent: "CompiledStateGraph") -> "ChatService":
    """装配对话 SSE 编排服务（延迟引入避免在模块初始化期拉起协调池与 agents）。"""
    from app.modules.chat.service import ChatService

    return ChatService(agent=agent)
