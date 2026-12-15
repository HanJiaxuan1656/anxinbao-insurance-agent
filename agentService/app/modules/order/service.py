from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.schemas import PageResult, PaginationParams
from app.core.exceptions import ApplicationError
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
from app.modules.policy.snapshot import issued_profile
from app.modules.pricing.engine import build_schema_read, validate_and_normalize_answers
from app.modules.pricing.exceptions import InvalidPricingParamsError
from app.modules.pricing.models import PremiumQuote
from app.modules.pricing.repository import PricingRepository
from app.modules.pricing.terms import BUSINESS_TZ, PERIOD_KEY, product_age_limits, product_terms
from app.modules.product.models import Product

from .issuance import original_answers, verify_application
from .plan_refs import OrderPlanRefs
from .repository import OrderRepository
from .schemas import OrderCreate, OrderPaymentResult, OrderRead


_QUOTE_RESERVED = "该报价已有订单，请在“我的订单”中查看。重新投保请先取消待支付订单或重新试算"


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
        self.pricing_repository = PricingRepository(session)

    @asynccontextmanager
    async def _transaction(self) -> AsyncIterator[None]:
        """包括幂等重放和校验失败的路径也要及时释放订单、方案行锁。"""
        try:
            yield
            await self.session.commit()
        except BaseException:
            await self.session.rollback()
            raise

    async def list_orders(self, user_id: int) -> list[OrderRead]:
        orders = await self.repository.list_by_user(user_id)
        return [OrderRead.model_validate(order) for order in orders]

    async def list_orders_paged(
        self, user_id: int, pagination: PaginationParams
    ) -> PageResult[OrderRead]:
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

    @staticmethod
    def _replay_order(existing: Order, user_id: int, fingerprint: str) -> OrderRead:
        if existing.user_id != user_id or existing.idempotency_fingerprint != fingerprint:
            raise OrderConflictError("投保信息与原订单不一致或无法核对，请在“我的订单”中查看原订单")
        return OrderRead.model_validate(existing)

    async def _validate_quote_terms(
        self, product: Product, quote: PremiumQuote, quote_answers: dict[str, Any],
    ) -> None:
        """只复核可承保的条件。保留已受理订单的报价金额、有效期和已签发结果。"""
        scenario = quote.request_params.get("scenario", "premium_by_coverage")
        configured = await self.pricing_repository.get_active_pricing_schema(product.id, scenario)
        try:
            schema = build_schema_read(product, configured, scenario=scenario)
            normalized = validate_and_normalize_answers(schema, quote_answers)
        except InvalidPricingParamsError as exc:
            raise InvalidOrderQuoteError(f"报价与产品投保条件不符，请重新试算。{exc.message}") from exc
        if normalized != quote_answers:
            raise InvalidOrderQuoteError("报价参数与当前产品不一致，请重新试算")

    async def create_order(self, user_id: int, data: OrderCreate) -> OrderRead:
        try:
            async with self._transaction():
                return await self._create_order(user_id, data)
        except IntegrityError as exc:
            # 兼容未锁报价的旧写入端。事务已回滚，只转换 V21 报价索引的冲突。
            # psycopg 将约束名放在 diag 中，asyncpg 在原始驱动异常上提供它。
            original = exc.orig
            constraint = getattr(getattr(original, "diag", None), "constraint_name", None)
            if constraint is None:
                constraint = getattr(original.__cause__, "constraint_name", None)
            if constraint != "uk_orders_active_quote":
                raise
            raise OrderConflictError(_QUOTE_RESERVED) from exc

    async def _create_order(self, user_id: int, data: OrderCreate) -> OrderRead:
        idempotency_key = (
            f"checkout:{user_id}:{data.client_request_id.strip()}"
            if data.client_request_id
            else f"quote-checkout:{user_id}:{data.quote_id}"
        )
        fingerprint = build_order_fingerprint(user_id, data)

        linked = None
        if data.plan_id and data.plan_item_id:
            linked = await self.repository.lock_plan_item(user_id, data.plan_id, data.plan_item_id)
            if linked is None:
                raise InvalidOrderQuoteError("关联的保险方案或方案明细不存在")

        # 同一方案先串行化。已受理的请求不因报价过期或方案已支付而改变结果。
        existing = await self.repository.find_by_idempotency_key(idempotency_key)
        if existing is not None:
            if existing.status != "cancelled":
                return self._replay_order(existing, user_id, fingerprint)
            # 旧版遇到本身含 :cancelled: 的请求编号时不会改写键，重投前先释放唯一键。
            existing.idempotency_key = None
            await self.session.flush()

        # 同一报价的不同请求编号也必须串行。锁后用新语句看到等待期间提交的订单。
        found_quote = await self.pricing_repository.find_owned_quote(user_id, data.quote_id, for_update=True)
        if found_quote is None:
            raise InvalidOrderQuoteError("试算报价单不存在或不属于当前用户，请重新试算")
        reserved = await self.repository.find_other_checkout(user_id, data.quote_id)
        if reserved is not None:
            if reserved.idempotency_key == idempotency_key:
                return self._replay_order(reserved, user_id, fingerprint)
            raise OrderConflictError(_QUOTE_RESERVED)

        now = datetime.now(timezone.utc)
        quote, product = found_quote
        if product.status != "active":
            raise InvalidOrderQuoteError("对应保险产品已下架，暂无法投保")
        if now >= _normalize_dt(quote.expires_at):
            raise InvalidOrderQuoteError("试算报价单已失效，请重新试算保费")

        quote_answers = original_answers(quote, product)
        terms = product_terms(product)
        underwriting_parties = evaluate_underwriting(
            data, quote_answers, today=now.astimezone(BUSINESS_TZ).date(),
            age_limits=product_age_limits(product),
            health_required=terms.health_required,
            guardian_required=terms.guardian_required,
        )
        await self._validate_quote_terms(product, quote, quote_answers)

        item_snapshot: dict[str, Any] = {
            "product_id": product.id,
            "product_name": product.name,
            "category": product.category,
            "insurer": product.insurer,
            "quote_id": str(quote.id),
            "plan_code": quote_answers.get("plan_code"),
            "coverage_amount": quote_answers["coverage.coverage_amount"],
            "payment_period": quote_answers.get("coverage.payment_period"),
            "coverage_period": quote_answers[PERIOD_KEY],
            "premium_amount": float(quote.total_premium),
        }
        rec_snapshot: dict[str, Any] = {
            "holder": underwriting_parties["holder"],
            "insured": underwriting_parties["insured"],
            "beneficiary": underwriting_parties["beneficiary"],
            "quote_answers": quote_answers,
            "pricing_mode": quote.pricing_mode,
            "disclosures_accepted": True,
            "health_disclosure_required": terms.health_required,
            "health_abnormal": data.health_disclosure.has_abnormal if terms.health_required else None,
        }
        if linked is not None:
            if linked.item.product_id != product.id:
                raise InvalidOrderQuoteError("试算产品与保险方案明细产品不一致")
            if linked.item.status == "insured":
                raise OrderConflictError("该方案产品已投保，请勿重复下单")
            if linked.item.status != "uninsured" or await self.repository.has_pending_order_for_item(
                user_id, linked.item
            ):
                raise OrderConflictError("该方案产品已有待支付订单，请在我的订单中支付或取消")
            refs = {"plan_id": str(linked.plan.id), "plan_item_id": str(linked.item.id)}
            item_snapshot.update(refs)
            rec_snapshot.update(
                **refs,
                plan_name=linked.plan.plan_name,
                recommendation_reason=linked.item.recommendation_reason,
                insured_profile=linked.plan.insured_profile,
            )

        order_id = uuid4()
        order = await self.repository.insert_order_if_absent(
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
        if order is None:
            # 直投及跨方案请求没有共用的方案行锁，以唯一键写入结果为准。
            existing = await self.repository.find_by_idempotency_key(idempotency_key)
            if existing is None or existing.status == "cancelled":
                raise OrderConflictError("订单状态已变化，请刷新订单列表后重试")
            return self._replay_order(existing, user_id, fingerprint)
        if linked is not None:
            linked.set_status("applying")
        return OrderRead.model_validate(order)

    async def pay_order(self, user_id: int, order_id: UUID) -> OrderPaymentResult:
        async with self._transaction():
            return await self._pay_order(user_id, order_id)

    async def _pay_order(self, user_id: int, order_id: UUID) -> OrderPaymentResult:
        now = datetime.now(timezone.utc)
        order = await self.repository.find_owned(user_id, order_id, for_update=True)
        if order is None:
            raise OrderNotFoundError
        if order.status == "cancelled":
            raise OrderConflictError("订单已取消，无法完成支付")

        refs = OrderPlanRefs.from_snapshots(order.items, order.recommendation_snapshot)
        if not refs.valid:
            raise InvalidOrderQuoteError("订单明细或方案关联信息异常，请取消订单后重新投保")
        first_item = order.items[0]
        snapshot = order.recommendation_snapshot or {}
        plan_uuid, item_uuid = refs.plan_id, refs.item_id

        application_no = (
            f"APP-{item_uuid.hex[:16].upper()}"
            if item_uuid is not None
            else f"APP-ORD-{order.id.hex[:16].upper()}"
        )

        # 已完成订单幂等返回既有订单与保单
        if order.status in {"completed", "paid"}:
            existing_pair = await self.repository.find_policy_by_application_no(user_id, application_no)
            if existing_pair is not None:
                return OrderPaymentResult(
                    order=OrderRead.model_validate(order),
                    policy=PolicyRepository._to_read(existing_pair[0], existing_pair[1]),
                )
            raise OrderConflictError("订单已支付，但未找到关联保单，请联系客服核实")

        # 显式状态机白名单：仅 pending_payment 允许进入出单流程
        if order.status != "pending_payment":
            raise OrderConflictError(f"当前订单状态（{order.status}）不允许执行支付出单")

        if len(order.quote_ids) != 1 or first_item.get("quote_id") != str(order.quote_ids[0]):
            raise InvalidOrderQuoteError("订单缺少匹配的试算报价，请取消订单后重新试算")
        # 旧库可能已有多笔直投订单。既有保单仍可重放，重复待支付单只允许取消。
        if await self.repository.find_other_checkout(user_id, order.quote_ids[0], exclude_order_id=order.id):
            raise OrderConflictError("该报价关联多笔订单，请在“我的订单”中核对并取消多余的待支付订单")
        # 报价有效期在下单时校验。续付核对原报价和核保快照，不按当前价格重算。
        quoted = await self.pricing_repository.find_owned_quote(user_id, order.quote_ids[0])
        if quoted is None:
            raise InvalidOrderQuoteError("原试算报价不存在或不属于当前用户，请取消订单后重新试算")
        quote, product = quoted
        if product.id != first_item.get("product_id") or quote.total_premium != order.total_premium:
            raise InvalidOrderQuoteError("订单产品或金额与原试算报价不一致，请取消订单后重新试算")
        if product.status != "active":
            raise InvalidOrderQuoteError("订单关联产品已下架，暂无法承保出单")

        quote_answers = original_answers(quote, product)
        application = verify_application(snapshot, first_item, quote, quote_answers)
        terms = product_terms(product)
        if terms.health_required and application.health_abnormal is not False:
            raise InvalidOrderQuoteError("该订单缺少有效的健康告知，请取消后重新投保")
        if terms.guardian_required and (
            application.insured.relation_to_holder != "child"
            or application.holder.id_age is None or application.holder.id_age < 18
        ):
            raise InvalidOrderQuoteError("该订单缺少有效的成年监护人信息，请取消后重新投保")
        await self._validate_quote_terms(product, quote, quote_answers)
        expires_at = compute_policy_expiry(now, quote_answers)

        if plan_uuid is not None and item_uuid is not None:
            linked = await self.repository.lock_plan_item(user_id, plan_uuid, item_uuid)
            if linked is None or linked.item.product_id != product.id:
                raise InvalidOrderQuoteError("关联保险方案项不存在或产品不匹配，请取消订单后重新投保")
            if linked.item.status != "applying":
                raise OrderConflictError("关联方案项不处于投保中，无法支付")
            if await self.repository.has_pending_order_for_item(
                user_id, linked.item, exclude_order_id=order.id
            ):
                raise OrderConflictError("该方案产品有多笔待支付订单，请先取消多余订单")
            linked.set_status("insured")

        if await self.repository.find_policy_by_application_no(user_id, application_no):
            raise OrderConflictError("该投保单号已有保单，无法重复支付")

        policy_id = uuid4()

        policy_snapshot: dict[str, Any] = {
            "order_number": order.order_number,
            "quote_ids": [str(q) for q in (order.quote_ids or [])],
            "quote_answers": quote_answers,
            "pricing_mode": quote.pricing_mode,
            "insured_relation": application.insured.relation_to_holder,
            "insured_profile": issued_profile(quote_answers),
        }
        if plan_uuid is not None and item_uuid is not None:
            policy_snapshot.update(
                {
                    "plan_id": str(plan_uuid),
                    "plan_item_id": str(item_uuid),
                    "plan_name": snapshot.get("plan_name"),
                    "recommendation_reason": snapshot.get("recommendation_reason"),
                    "recommendation_profile": snapshot.get("insured_profile") or {},
                }
            )

        coverage_snapshot = {
            "product_name": product.name,
            "category": product.category,
            "insurer": product.insurer,
            "highlights": product.highlights if isinstance(product.highlights, list) else [],
            "plan_code": quote_answers.get("plan_code"),
            "payment_period": quote_answers.get("coverage.payment_period"),
            "coverage_period": quote_answers[PERIOD_KEY],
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
            holder_name=application.holder.name,
            insured_name=application.insured.name,
            insured_id_no_masked=application.insured.id_no_masked,
            insured_phone=application.insured.phone,
            coverage_amount=Decimal(str(quote_answers["coverage.coverage_amount"])),
            premium_amount=order.total_premium,
            payment_frequency="annual",
            beneficiary=snapshot["beneficiary"],
            policy_snapshot=policy_snapshot,
            coverage_snapshot=coverage_snapshot,
            paid_at=now,
            issued_at=now,
        )
        await self.repository.create_policy(policy_orm)

        order.status = "completed"
        if not order.confirmation_id:
            order.confirmation_id = f"CONF-{order.id.hex[:16].upper()}"
        # UPDATE 触发 onupdate=func.now() 后 updated_at 会被标记为过期，
        # 异步会话提交前需显式 flush + refresh，避免后续 Pydantic 序列化触发 MissingGreenlet。
        await self.session.flush()
        await self.session.refresh(order)

        return OrderPaymentResult(
            order=OrderRead.model_validate(order),
            policy=PolicyRepository._to_read(policy_orm, product),
        )

    async def cancel_order(self, user_id: int, order_id: UUID) -> OrderRead:
        async with self._transaction():
            order = await self.repository.find_owned(user_id, order_id, for_update=True)
            if order is None:
                raise OrderNotFoundError
            if order.status == "cancelled":
                return OrderRead.model_validate(order)
            if order.status != "pending_payment":
                raise OrderConflictError("当前订单已完成支付或出单，无法取消")

            refs = OrderPlanRefs.from_snapshots(order.items, order.recommendation_snapshot)
            linked = await self.repository.lock_cancellable_item(user_id, refs)
            # 无法唯一核实关联时只取消订单，不更改其他方案或已投保明细。
            if linked is not None and linked.item.status != "insured":
                still_pending = await self.repository.has_pending_order_for_item(
                    user_id, linked.item, exclude_order_id=order.id
                )
                linked.set_status("applying" if still_pending else "uninsured")

            order.status = "cancelled"
            # 释放原始幂等键，允许用户取消后使用同一报价单重新填写并下单。
            order.idempotency_key = None
            await self.session.flush()
            await self.session.refresh(order)
            return OrderRead.model_validate(order)
