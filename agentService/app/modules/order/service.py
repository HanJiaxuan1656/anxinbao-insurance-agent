from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.common.schemas import PageResult, PaginationParams
from app.core.exceptions import ApplicationError
from app.modules.insurance_plan.service import InsurancePlanService
from app.modules.order.exceptions import (
    InvalidOrderQuoteError,
    OrderConflictError,
)
from app.modules.order.models import Order
from app.modules.order.underwriting import (
    build_order_fingerprint,
    compute_policy_expiry,
    evaluate_underwriting,
)
from app.modules.policy.models import Policy
from app.modules.policy.repository import PolicyRepository
from app.modules.pricing.repository import PricingRepository

from .repository import OrderRepository
from .schemas import OrderCreate, OrderPaymentResult, OrderRead


class OrderNotFoundError(ApplicationError):
    status_code = 404
    code = "ORDER_NOT_FOUND"
    message = "订单不存在或不属于当前用户"


def _normalize_dt(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


class OrderService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repository = OrderRepository(session)
        self.plan_service = InsurancePlanService(session)
        self.pricing_repository = PricingRepository(session)

    async def list_orders(self, user_id: int) -> list[OrderRead]:
        await self.plan_service.backfill_insured_assets(user_id)
        orders = await self.repository.list_by_user(user_id)
        return [OrderRead.model_validate(order) for order in orders]

    async def list_orders_paged(
        self, user_id: int, pagination: PaginationParams
    ) -> PageResult[OrderRead]:
        await self.plan_service.backfill_insured_assets(user_id)
        orders, total = await self.repository.list_by_user_paged(user_id, pagination)
        return PageResult(
            items=[OrderRead.model_validate(order) for order in orders],
            page=pagination.page,
            page_size=pagination.page_size,
            total=total,
        )

    async def get_order(self, user_id: int, order_id: UUID) -> OrderRead:
        order = await self.repository.find_owned(user_id, order_id)
        if order is None:
            raise OrderNotFoundError
        return OrderRead.model_validate(order)

    async def create_order(self, user_id: int, data: OrderCreate) -> OrderRead:
        now = datetime.now(timezone.utc)
        found_quote = await self.pricing_repository.find_owned_quote(user_id, data.quote_id)
        if found_quote is None:
            raise InvalidOrderQuoteError("试算报价单不存在或不属于当前用户，请重新试算")

        quote, product = found_quote
        if product.status != "active":
            raise InvalidOrderQuoteError("对应保险产品已下架，暂无法投保")
        if now >= _normalize_dt(quote.expires_at):
            raise InvalidOrderQuoteError("试算报价单已失效，请重新试算保费")

        quote_answers = dict(
            quote.answers or (quote.request_params or {}).get("answers") or {}
        )

        plan_orm = None
        plan_item_orm = None
        if data.plan_id and data.plan_item_id:
            plan_tuple = await self.repository.find_owned_plan_item(
                user_id, data.plan_id, data.plan_item_id, for_update=False
            )
            if plan_tuple is None:
                raise InvalidOrderQuoteError("关联的保险方案或方案明细不存在")
            plan_orm, plan_item_orm, _ = plan_tuple
            if plan_item_orm.product_id != product.id:
                raise InvalidOrderQuoteError("试算产品与保险方案明细产品不一致")
            if plan_item_orm.status == "insured":
                raise OrderConflictError("该方案产品已投保，请勿重复下单")

        underwriting_parties = evaluate_underwriting(data, quote_answers)

        idempotency_key = (
            f"checkout:{user_id}:{data.client_request_id.strip()}"
            if data.client_request_id
            else f"quote-checkout:{user_id}:{quote.id}"
        )
        fingerprint = build_order_fingerprint(user_id, data)

        existing = await self.repository.find_by_idempotency_key(idempotency_key)
        if existing is not None and existing.status != "cancelled":
            if (
                existing.idempotency_fingerprint
                and existing.idempotency_fingerprint != fingerprint
            ):
                raise OrderConflictError("重复提交的投保单参数与原订单不一致")
            return OrderRead.model_validate(existing)

        coverage_amount_raw = quote_answers.get("coverage.coverage_amount")
        coverage_amount = (
            float(Decimal(str(coverage_amount_raw)))
            if coverage_amount_raw is not None
            else None
        )

        item_snapshot: dict[str, Any] = {
            "product_id": product.id,
            "product_name": product.name,
            "category": product.category,
            "insurer": product.insurer,
            "quote_id": str(quote.id),
            "plan_code": quote_answers.get("plan_code"),
            "coverage_amount": coverage_amount,
            "payment_period": quote_answers.get("coverage.payment_period"),
            "coverage_period": quote_answers.get("coverage.coverage_period"),
            "premium_amount": float(quote.total_premium),
        }
        if plan_orm is not None and plan_item_orm is not None:
            item_snapshot["plan_id"] = str(plan_orm.id)
            item_snapshot["plan_item_id"] = str(plan_item_orm.id)

        rec_snapshot: dict[str, Any] = {
            "holder": underwriting_parties["holder"],
            "insured": underwriting_parties["insured"],
            "beneficiary": underwriting_parties["beneficiary"],
            "quote_answers": quote_answers,
            "pricing_mode": quote.pricing_mode,
            "disclosures_accepted": True,
        }
        if plan_orm is not None and plan_item_orm is not None:
            rec_snapshot.update(
                {
                    "plan_id": str(plan_orm.id),
                    "plan_item_id": str(plan_item_orm.id),
                    "plan_name": plan_orm.plan_name,
                    "recommendation_reason": plan_item_orm.recommendation_reason,
                    "insured_profile": plan_orm.insured_profile,
                }
            )

        order_id = uuid4()
        order = Order(
            id=order_id,
            user_id=user_id,
            order_number=f"ORD-{now:%Y%m%d}-{order_id.hex[:12].upper()}",
            confirmation_id=None,
            idempotency_key=idempotency_key,
            idempotency_fingerprint=fingerprint,
            items=[item_snapshot],
            quote_ids=[quote.id],
            total_premium=quote.total_premium,
            recommendation_snapshot=rec_snapshot,
            status="pending_payment",
        )
        try:
            await self.repository.create_order(order)
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        return OrderRead.model_validate(order)

    async def pay_order(self, user_id: int, order_id: UUID) -> OrderPaymentResult:
        now = datetime.now(timezone.utc)
        order = await self.repository.find_owned(user_id, order_id, for_update=True)
        if order is None:
            raise OrderNotFoundError
        if order.status == "cancelled":
            raise OrderConflictError("订单已取消，无法完成支付")

        snapshot = dict(order.recommendation_snapshot or {})
        items = list(order.items or [])
        first_item = dict(items[0]) if items and isinstance(items[0], dict) else {}

        raw_plan_id = first_item.get("plan_id") or snapshot.get("plan_id")
        raw_item_id = first_item.get("plan_item_id") or snapshot.get("plan_item_id")
        plan_uuid = UUID(str(raw_plan_id)) if raw_plan_id else None
        item_uuid = UUID(str(raw_item_id)) if raw_item_id else None

        application_no = (
            f"APP-{item_uuid.hex[:16].upper()}"
            if item_uuid is not None
            else f"APP-ORD-{order.id.hex[:16].upper()}"
        )

        # 已完成订单幂等返回既有订单与保单
        if order.status in {"completed", "paid"}:
            existing_pair = await self.repository.find_policy_by_application_no(application_no)
            if existing_pair is not None:
                return OrderPaymentResult(
                    order=OrderRead.model_validate(order),
                    policy=PolicyRepository._to_read(existing_pair[0], existing_pair[1]),
                )
            raise OrderConflictError("订单已支付，但未找到关联保单，请联系客服核实")

        # 显式状态机白名单：仅 pending_payment 允许进入出单流程
        if order.status != "pending_payment":
            raise OrderConflictError(f"当前订单状态（{order.status}）不允许执行支付出单")

        product_id = first_item.get("product_id")
        if product_id is None:
            raise InvalidOrderQuoteError("订单缺少承保产品信息")
        product = await self.repository.find_active_product(int(product_id))
        if product is None:
            raise InvalidOrderQuoteError("订单关联产品已下架，暂无法承保出单")

        try:
            if plan_uuid is not None and item_uuid is not None:
                plan_tuple = await self.repository.find_owned_plan_item(
                    user_id, plan_uuid, item_uuid, for_update=True
                )
                if plan_tuple is None:
                    raise InvalidOrderQuoteError("关联保险方案项不存在")
                plan_orm, target_item, all_items = plan_tuple
                if target_item.status == "insured":
                    raise OrderConflictError("该方案产品已完成投保，请勿重复支付")
                target_item.status = "insured"
                plan_orm.status = (
                    "insured"
                    if all(item.status == "insured" for item in all_items)
                    else "applying"
                )
                await self.session.flush()

            existing_pair = await self.repository.find_policy_by_application_no(application_no)
            if existing_pair is not None:
                policy_orm, policy_product = existing_pair
            else:
                quote_answers = dict(snapshot.get("quote_answers") or {})
                holder_info = dict(snapshot.get("holder") or {})
                insured_info = dict(snapshot.get("insured") or {})
                beneficiary_info = snapshot.get("beneficiary")

                raw_cov = first_item.get("coverage_amount") or quote_answers.get("coverage.coverage_amount")
                coverage_amount = (
                    Decimal(str(raw_cov)) if raw_cov is not None else None
                )
                expires_at = compute_policy_expiry(now, quote_answers)
                policy_id = uuid4()

                policy_snapshot: dict[str, Any] = {
                    "order_number": order.order_number,
                    "quote_ids": [str(q) for q in (order.quote_ids or [])],
                    "quote_answers": quote_answers,
                    "pricing_mode": snapshot.get("pricing_mode"),
                    "insured_relation": insured_info.get("relation_to_holder"),
                }
                if plan_uuid is not None and item_uuid is not None:
                    policy_snapshot.update(
                        {
                            "plan_id": str(plan_uuid),
                            "plan_item_id": str(item_uuid),
                            "plan_name": snapshot.get("plan_name"),
                            "recommendation_reason": snapshot.get("recommendation_reason"),
                            "insured_profile": snapshot.get("insured_profile") or {},
                        }
                    )

                coverage_snapshot = {
                    "product_name": product.name,
                    "category": product.category,
                    "insurer": product.insurer,
                    "highlights": product.highlights if isinstance(product.highlights, list) else [],
                    "plan_code": quote_answers.get("plan_code"),
                    "payment_period": quote_answers.get("coverage.payment_period"),
                    "coverage_period": quote_answers.get("coverage.coverage_period"),
                }

                policy_orm = Policy(
                    id=policy_id,
                    user_id=user_id,
                    product_id=product.id,
                    policy_number=f"POL-{now:%Y%m%d}-{policy_id.hex[:12].upper()}",
                    application_no=application_no,
                    status="active",
                    effective_at=now,
                    expires_at=expires_at,
                    holder_name=holder_info.get("name"),
                    insured_name=insured_info.get("name"),
                    insured_id_no_masked=insured_info.get("id_no_masked"),
                    insured_phone=insured_info.get("phone"),
                    coverage_amount=coverage_amount,
                    premium_amount=order.total_premium,
                    payment_frequency="annual",
                    beneficiary=beneficiary_info if isinstance(beneficiary_info, dict) else None,
                    policy_snapshot=policy_snapshot,
                    coverage_snapshot=coverage_snapshot,
                    paid_at=now,
                    issued_at=now,
                )
                await self.repository.create_policy(policy_orm)
                policy_product = product

            order.status = "completed"
            if not order.confirmation_id:
                order.confirmation_id = f"CONF-{order.id.hex[:16].upper()}"
            # UPDATE 触发 onupdate=func.now() 后 updated_at 会被标记为过期，
            # 异步会话提交前需显式 flush + refresh，避免后续 Pydantic 序列化触发 MissingGreenlet。
            await self.session.flush()
            await self.session.refresh(order)
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        return OrderPaymentResult(
            order=OrderRead.model_validate(order),
            policy=PolicyRepository._to_read(policy_orm, policy_product),
        )

    async def cancel_order(self, user_id: int, order_id: UUID) -> OrderRead:
        order = await self.repository.find_owned(user_id, order_id, for_update=True)
        if order is None:
            raise OrderNotFoundError
        if order.status == "cancelled":
            return OrderRead.model_validate(order)
        if order.status != "pending_payment":
            raise OrderConflictError("当前订单已完成支付或出单，无法取消")

        try:
            order.status = "cancelled"
            # 释放原始幂等键，允许用户取消后使用同一报价单重新填写并下单。
            if order.idempotency_key and ":cancelled:" not in order.idempotency_key:
                order.idempotency_key = (
                    f"{order.idempotency_key}:cancelled:{order.id.hex[:8]}"
                )[:160]
            await self.session.flush()
            await self.session.refresh(order)
            await self.session.commit()
        except Exception:
            await self.session.rollback()
            raise

        return OrderRead.model_validate(order)
