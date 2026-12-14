from datetime import datetime, timedelta, timezone
from decimal import Decimal
import re
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.pagination import paginate_scalars
from app.common.schemas import PaginationParams
from app.modules.insurance_plan.models import (
    InsurancePlan,
    InsurancePlanConfirmation,
    InsurancePlanItem,
)
from app.modules.insurance_plan.schemas import (
    InsurancePlanDelete,
    InsurancePlanCreate,
    InsurancePlanItemCreate,
    InsurancePlanItemRead,
    InsurancePlanRead,
    PersonalProfileRead,
)
from app.modules.order.models import Order
from app.modules.policy.models import Policy
from app.modules.product.models import Product
from app.modules.insurance_plan.exceptions import (
    InsurancePlanItemNotFoundError,
    InsurancePlanNotDeletableError,
    InsurancePlanNotFoundError,
    InvalidPlanProductsError,
)


class InsurancePlanRepository:
    def __init__(self, session: AsyncSession):
        self.session = session

    async def validate_products(
        self,
        data: InsurancePlanCreate,
        *,
        for_update: bool = False,
    ) -> dict[int, Product]:
        """校验方案中每个产品的存在性、在售状态及名称/险种一致性。"""
        product_ids = [item.product_id for item in data.items]
        statement = select(Product).where(Product.id.in_(product_ids))
        if for_update:
            statement = statement.with_for_update(read=True)
        products = (await self.session.scalars(statement)).all()
        products_by_id = {product.id: product for product in products}

        missing = [
            product_id
            for product_id in product_ids
            if product_id not in products_by_id
        ]
        inactive = [
            product.id for product in products if product.status != "active"
        ]
        mismatched = []
        for item in data.items:
            product = products_by_id.get(item.product_id)
            if product is None or product.status != "active":
                continue
            if (
                item.product_name.strip() != product.name.strip()
                or item.category != product.category
            ):
                mismatched.append(
                    f"产品 {item.product_id} 信息不一致"
                    f"（草稿为「{item.product_name}」/{item.category}，"
                    f"实际为「{product.name}」/{product.category}）"
                )

        errors = []
        if missing:
            errors.append(f"以下产品不存在：{', '.join(map(str, missing))}")
        if inactive:
            errors.append(f"以下产品已下架或不可推荐：{', '.join(map(str, inactive))}")
        if mismatched:
            errors.extend(mismatched)
        if errors:
            raise InvalidPlanProductsError(
                "；".join(errors) + "。请重新查询候选产品后修正方案。"
            )
        return products_by_id

    async def get_or_create_confirmation(
        self, *, user_id: int, thread_id: UUID, draft_id: UUID
    ) -> tuple[InsurancePlanConfirmation, bool]:
        """用复合主键争取首次保存权，只有插入成功的事务可以创建方案。"""
        receipt = InsurancePlanConfirmation
        created = await self.session.scalar(
            insert(receipt)
            .values(user_id=user_id, thread_id=thread_id, draft_id=draft_id)
            .on_conflict_do_nothing(index_elements=[receipt.thread_id, receipt.draft_id])
            .returning(receipt)
        )
        if created is not None:
            return created, True

        # 使用独立语句读取并发事务已提交的结果，包括方案删除后置空的 plan_id。
        existing = await self.session.execute(
            select(receipt)
            .where(receipt.thread_id == thread_id, receipt.draft_id == draft_id)
            .execution_options(populate_existing=True)
        )
        return existing.scalar_one(), False

    async def create(
        self,
        user_id: int,
        data: InsurancePlanCreate,
    ) -> InsurancePlan:
        await self.validate_products(data, for_update=True)

        # 1.计算方案年缴总预算
        item_budgets = [
            item.annual_premium_budget
            for item in data.items
            if item.annual_premium_budget is not None
        ]
        annual_premium_budget = (
            sum(item_budgets, Decimal("0"))
            if item_budgets
            else None
        )

        # 2.保存保险方案
        plan = InsurancePlan(
            user_id=user_id,
            plan_name=data.plan_name,
            summary=data.summary,
            insured_profile=data.insured_profile,
            annual_premium_budget=annual_premium_budget,
            status=data.status,
        )
        self.session.add(plan)
        await self.session.flush()

        # 3.保存方案项
        plan_items = [
            InsurancePlanItem(
                plan_id=plan.id,
                product_id=item.product_id,
                priority=item.priority,
                recommendation_reason=item.recommendation_reason,
                annual_premium_budget=item.annual_premium_budget,
            )
            for item in data.items
        ]
        self.session.add_all(plan_items)
        return plan

    async def delete(
        self,
        user_id: int,
        data: InsurancePlanDelete,
        *,
        require_found: bool = False,
    ) -> tuple[list[UUID], list[UUID]]:
        conditions = [InsurancePlan.user_id == user_id]
        if data.plan_id is not None:
            conditions.append(InsurancePlan.id == data.plan_id)

        plans = list(
            (
                await self.session.scalars(
                    select(InsurancePlan)
                    .where(*conditions)
                    .order_by(InsurancePlan.id)
                    .with_for_update()
                )
            ).all()
        )
        if not plans:
            if require_found and data.plan_id is not None:
                raise InsurancePlanNotFoundError
            return [], []

        candidate_ids = [plan.id for plan in plans]
        protected_item_plan_ids = set(
            (
                await self.session.scalars(
                    select(InsurancePlanItem.plan_id)
                    .where(
                        InsurancePlanItem.plan_id.in_(candidate_ids),
                        InsurancePlanItem.status != "uninsured",
                    )
                    .distinct()
                )
            ).all()
        )

        deletable_ids: list[UUID] = []
        protected_ids: list[UUID] = []
        for plan in plans:
            if plan.status != "uninsured" or plan.id in protected_item_plan_ids:
                protected_ids.append(plan.id)
            else:
                deletable_ids.append(plan.id)

        if data.plan_id is not None and protected_ids:
            raise InsurancePlanNotDeletableError

        if not deletable_ids:
            return [], protected_ids

        # 数据库的 ON DELETE CASCADE 同时删除对应方案明细。
        statement = (
            delete(InsurancePlan)
            .where(
                InsurancePlan.user_id == user_id,
                InsurancePlan.id.in_(deletable_ids),
            )
            .returning(InsurancePlan.id)
        )
        result = await self.session.scalars(statement)
        return list(result.all()), protected_ids

    async def find_profiles(self, user_id: int) -> list[PersonalProfileRead]:
        statement = (
            select(
                InsurancePlan.id.label("plan_id"),
                InsurancePlan.plan_name,
                InsurancePlan.insured_profile,
                InsurancePlan.created_at,
                InsurancePlan.updated_at,
            )
            .where(
                InsurancePlan.user_id == user_id,
                func.jsonb_typeof(InsurancePlan.insured_profile) == "object",
                InsurancePlan.insured_profile != {},
            )
            .order_by(
                InsurancePlan.updated_at.desc(),
                InsurancePlan.created_at.desc(),
                InsurancePlan.id.asc(),
            )
        )
        rows = await self.session.execute(statement)
        return [PersonalProfileRead.model_validate(row) for row in rows.mappings()]

    @staticmethod
    def _to_item_read(item: InsurancePlanItem, product: Product) -> InsurancePlanItemRead:
        return InsurancePlanItemRead(
            id=item.id,
            product_id=item.product_id,
            product_name=product.name,
            category=product.category,
            image_url=product.image_url,
            priority=item.priority,
            recommendation_reason=item.recommendation_reason,
            annual_premium_budget=item.annual_premium_budget,
            status=item.status,
        )

    async def _load_plan_read(self, plan_orm: InsurancePlan) -> InsurancePlanRead:
        rows = (
            await self.session.execute(
                select(InsurancePlanItem, Product)
                .join(Product, Product.id == InsurancePlanItem.product_id)
                .where(InsurancePlanItem.plan_id == plan_orm.id)
                .order_by(InsurancePlanItem.priority)
            )
        ).all()
        items = [self._to_item_read(item, product) for item, product in rows]
        return InsurancePlanRead(
            id=plan_orm.id,
            plan_name=plan_orm.plan_name,
            summary=plan_orm.summary,
            insured_profile=plan_orm.insured_profile,
            annual_premium_budget=plan_orm.annual_premium_budget,
            status=plan_orm.status,
            created_at=plan_orm.created_at,
            updated_at=plan_orm.updated_at,
            items=items,
        )

    async def find_by_id(
        self,
        user_id: int,
        plan_id: UUID,
    ) -> InsurancePlanRead | None:
        plan_orm = await self.session.scalar(
            select(InsurancePlan).where(
                InsurancePlan.id == plan_id,
                InsurancePlan.user_id == user_id,
            )
        )
        if plan_orm is None:
            return None
        return await self._load_plan_read(plan_orm)

    async def mark_item_insured(
        self,
        user_id: int,
        plan_id: UUID,
        item_id: UUID,
    ) -> InsurancePlanItemRead:
        plan_orm = await self.session.scalar(
            select(InsurancePlan)
            .where(
                InsurancePlan.id == plan_id,
                InsurancePlan.user_id == user_id,
            )
            .with_for_update()
        )
        if plan_orm is None:
            raise InsurancePlanNotFoundError

        items = list(
            (
                await self.session.scalars(
                    select(InsurancePlanItem)
                    .where(InsurancePlanItem.plan_id == plan_id)
                    .order_by(InsurancePlanItem.priority)
                    .with_for_update()
                )
            ).all()
        )
        target_item = next((item for item in items if item.id == item_id), None)
        if target_item is None:
            raise InsurancePlanItemNotFoundError

        target_item.status = "insured"
        plan_orm.status = (
            "insured"
            if all(item.status == "insured" for item in items)
            else "applying"
        )
        await self.session.flush()

        product = await self.session.scalar(
            select(Product).where(Product.id == target_item.product_id)
        )
        if product is None:
            raise InvalidPlanProductsError(
                f"方案关联的产品不存在：{target_item.product_id}"
            )
        await self._ensure_demo_order_and_policy(
            user_id=user_id,
            plan_orm=plan_orm,
            item_orm=target_item,
            product=product,
        )
        return self._to_item_read(target_item, product)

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

    @staticmethod
    def _normalize_timestamp(value: datetime | None) -> datetime:
        if value is None:
            return datetime.now(timezone.utc)
        if value.tzinfo is None:
            return value.replace(tzinfo=timezone.utc)
        return value

    async def backfill_insured_assets(self, user_id: int) -> int:
        """为存量已投保方案项幂等补齐订单/保单及缺失的被保人画像，返回变更条数。"""
        rows = (
            await self.session.execute(
                select(InsurancePlan, InsurancePlanItem, Product)
                .join(
                    InsurancePlanItem,
                    InsurancePlanItem.plan_id == InsurancePlan.id,
                )
                .join(Product, Product.id == InsurancePlanItem.product_id)
                .where(
                    InsurancePlan.user_id == user_id,
                    InsurancePlanItem.status == "insured",
                )
                .order_by(
                    InsurancePlanItem.updated_at.asc(),
                    InsurancePlanItem.created_at.asc(),
                )
            )
        ).all()
        if not rows:
            return 0

        idempotency_keys = [
            f"plan-item:{plan.id}:{item.id}" for plan, item, _ in rows
        ]
        application_nos = [
            f"APP-{item.id.hex[:16].upper()}" for _, item, _ in rows
        ]
        existing_orders = {
            order.idempotency_key: order
            for order in (
                await self.session.scalars(
                    select(Order).where(Order.idempotency_key.in_(idempotency_keys))
                )
            ).all()
            if order.idempotency_key
        }
        # 新投保下单流程创建了以 quote/checkout 为幂等键的订单；
        # 识别已关联到有效订单 items[*].plan_item_id 的记录，避免回查时重复补单。
        user_orders = (
            await self.session.scalars(
                select(Order).where(
                    Order.user_id == user_id,
                    Order.status != "cancelled",
                )
            )
        ).all()
        orders_by_plan_item: dict[str, Order] = {}
        for user_order in user_orders:
            for item_entry in (user_order.items or []):
                if isinstance(item_entry, dict) and item_entry.get("plan_item_id"):
                    orders_by_plan_item[str(item_entry["plan_item_id"])] = user_order

        existing_policies = {
            policy.application_no: policy
            for policy in (
                await self.session.scalars(
                    select(Policy).where(Policy.application_no.in_(application_nos))
                )
            ).all()
            if policy.application_no
        }

        changed_count = 0
        for plan_orm, item_orm, product in rows:
            key = f"plan-item:{plan_orm.id}:{item_orm.id}"
            app_no = f"APP-{item_orm.id.hex[:16].upper()}"
            existing_order = existing_orders.get(key) or orders_by_plan_item.get(str(item_orm.id))
            existing_policy = existing_policies.get(app_no)
            if existing_order is not None and existing_policy is not None:
                changed_count += self._sync_policy_insured_snapshot(
                    existing_policy, plan_orm.insured_profile
                )
                continue

            ts = self._normalize_timestamp(
                item_orm.updated_at or item_orm.created_at
            )
            changed_count += await self._ensure_demo_order_and_policy(
                user_id=user_id,
                plan_orm=plan_orm,
                item_orm=item_orm,
                product=product,
                occurred_at=ts,
                existing_order=existing_order,
                has_existing_policy=existing_policy is not None,
                check_existing=False,
            )
            if existing_policy is not None:
                changed_count += self._sync_policy_insured_snapshot(
                    existing_policy, plan_orm.insured_profile
                )

        if changed_count > 0:
            await self.session.flush()
        return changed_count

    def _sync_policy_insured_snapshot(
        self, policy: Policy, raw_profile: Any
    ) -> int:
        """若已有保单缺少被保人称呼或画像快照，则从关联方案中幂等回填。"""
        profile = raw_profile if isinstance(raw_profile, dict) else {}
        changed = 0
        if not policy.insured_name:
            extracted_name = self._extract_profile_name(profile)
            if extracted_name:
                policy.insured_name = extracted_name
                changed += 1
        if not policy.holder_name:
            holder_name = self._extract_holder_name(profile)
            if holder_name:
                policy.holder_name = holder_name
                changed += 1
        snapshot = dict(policy.policy_snapshot or {})
        if profile and not snapshot.get("insured_profile"):
            snapshot["insured_profile"] = profile
            policy.policy_snapshot = snapshot
            changed += 1
        return changed

    async def _ensure_demo_order_and_policy(
        self,
        *,
        user_id: int,
        plan_orm: InsurancePlan,
        item_orm: InsurancePlanItem,
        product: Product,
        occurred_at: datetime | None = None,
        existing_order: Order | None = None,
        has_existing_policy: bool = False,
        check_existing: bool = True,
    ) -> int:
        """在确认方案项已投保时幂等补齐对应的演示订单与有效保单。"""
        now = self._normalize_timestamp(occurred_at)
        premium = (
            item_orm.annual_premium_budget
            if item_orm.annual_premium_budget is not None
            else (product.min_premium if product.min_premium is not None else Decimal("0.00"))
        )
        idempotency_key = f"plan-item:{plan_orm.id}:{item_orm.id}"
        application_no = f"APP-{item_orm.id.hex[:16].upper()}"
        order_number = f"ORD-{now:%Y%m%d}-{item_orm.id.hex[:12].upper()}"
        policy_number = f"POL-{now:%Y%m%d}-{item_orm.id.hex[:12].upper()}"
        profile = plan_orm.insured_profile if isinstance(plan_orm.insured_profile, dict) else {}
        insured_name = self._extract_profile_name(profile)
        holder_name = self._extract_holder_name(profile)
        highlights = product.highlights if isinstance(product.highlights, list) else []

        if check_existing:
            existing_order = await self.session.scalar(
                select(Order).where(Order.idempotency_key == idempotency_key)
            )
            has_existing_policy = (
                await self.session.scalar(
                    select(Policy).where(Policy.application_no == application_no)
                )
            ) is not None

        created = 0
        if existing_order is None:
            existing_order = Order(
                id=uuid4(),
                user_id=user_id,
                order_number=order_number,
                confirmation_id=f"CONF-{item_orm.id.hex[:16].upper()}",
                idempotency_key=idempotency_key,
                items=[
                    {
                        "plan_id": str(plan_orm.id),
                        "plan_item_id": str(item_orm.id),
                        "product_id": product.id,
                        "product_name": product.name,
                        "category": product.category,
                        "insurer": product.insurer,
                        "premium_amount": float(premium),
                    }
                ],
                quote_ids=[],
                total_premium=premium,
                recommendation_snapshot={
                    "plan_id": str(plan_orm.id),
                    "plan_name": plan_orm.plan_name,
                    "recommendation_reason": item_orm.recommendation_reason,
                    "insured_profile": profile,
                },
                status="completed",
            )
            self.session.add(existing_order)
            created += 1

        if not has_existing_policy:
            self.session.add(
                Policy(
                    id=uuid4(),
                    user_id=user_id,
                    product_id=product.id,
                    policy_number=policy_number,
                    application_no=application_no,
                    status="active",
                    effective_at=now,
                    expires_at=now + timedelta(days=365),
                    holder_name=holder_name,
                    insured_name=insured_name,
                    premium_amount=premium,
                    payment_frequency="annual",
                    policy_snapshot={
                        "plan_id": str(plan_orm.id),
                        "plan_item_id": str(item_orm.id),
                        "plan_name": plan_orm.plan_name,
                        "order_number": existing_order.order_number,
                        "recommendation_reason": item_orm.recommendation_reason,
                        "insured_profile": profile,
                    },
                    coverage_snapshot={
                        "product_name": product.name,
                        "category": product.category,
                        "insurer": product.insurer,
                        "highlights": highlights,
                    },
                    paid_at=now,
                    issued_at=now,
                )
            )
            created += 1
        if check_existing:
            await self.session.flush()
        return created

    async def find(self, user_id: int) -> list[InsurancePlanRead]:
        plans_orm: list[InsurancePlan] = (
            await self.session.scalars(
                select(InsurancePlan)
                .where(InsurancePlan.user_id == user_id)
                .order_by(InsurancePlan.created_at.desc())
            )
        ).all()

        return [await self._load_plan_read(plan_orm) for plan_orm in plans_orm]

    async def find_paged(
        self, user_id: int, pagination: PaginationParams
    ) -> tuple[list[InsurancePlanRead], int]:
        statement = (
            select(InsurancePlan)
            .where(InsurancePlan.user_id == user_id)
            .order_by(InsurancePlan.created_at.desc(), InsurancePlan.id.desc())
        )
        plans_orm, total = await paginate_scalars(self.session, statement, pagination)
        plans = [await self._load_plan_read(plan_orm) for plan_orm in plans_orm]
        return plans, total
