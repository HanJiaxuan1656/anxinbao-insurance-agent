from collections.abc import Iterable
from dataclasses import dataclass
import hashlib
import json
import re
from typing import Protocol
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.common.schemas import PageResult, PaginationParams
from app.infra.database import db_transaction
from app.modules.insurance_plan.exceptions import (
    InsurancePlanDraftConflictError,
    InsurancePlanNotDeletableError,
    InsurancePlanNotFoundError,
    InvalidPlanProductsError,
)
from app.modules.insurance_plan.models import InsurancePlan, InsurancePlanItem
from app.modules.insurance_plan.repository import (
    InsurancePlanRepository,
    LockedPlanItem,
)
from app.modules.insurance_plan.schemas import (
    InsurancePlanCreate,
    InsurancePlanDelete,
    InsurancePlanDeleteResult,
    InsurancePlanItemRead,
    InsurancePlanRead,
    PersonalProfileQueryResult,
    PlanChange,
    PlanTarget,
)
from app.modules.pricing.service import PricingService
from app.modules.product.models import Product
from app.modules.product.service import ProductService


@dataclass(frozen=True)
class PlanItemOrderRef:
    """供订单占用只读查询端口使用的轻量方案项标识，脱离订单域私有类。"""

    id: UUID
    plan_id: UUID
    product_id: int


class PendingPlanOrderLookup(Protocol):
    """查询待支付订单对方案及明细占用的只读端口，消除方案对订单仓储的直接耦合。"""

    async def pending_orders_by_plan(
        self,
        user_id: int,
        plan_ids: list[UUID],
        *,
        items: Iterable[PlanItemOrderRef] = (),
        exclude_order_id: UUID | None = None,
        protect_unresolved: bool = False,
    ) -> dict[UUID, dict[UUID, UUID | None]]: ...


def _profile_age(profile: dict) -> int | None:
    """只识别明确的单人周岁，不把月龄、天数或年龄段当作周岁。"""
    ages = set()
    for key in ("age", "insured_age", "年龄", "被保人年龄", "被保险人年龄"):
        raw = profile.get(key)
        if type(raw) is int or (type(raw) is float and raw.is_integer()):
            ages.add(int(raw))
        elif isinstance(raw, str) and (
            match := re.fullmatch(r"([+-]?\d{1,4})\s*(?:周?岁)?", raw.strip())
        ):
            ages.add(int(match.group(1)))
    if len(ages) > 1 or any(not 0 <= age <= 105 for age in ages):
        raise InvalidPlanProductsError(
            "被保人年龄信息冲突或超出范围，请确认实际周岁"
        )
    return next(iter(ages), None)


class InsurancePlanService:
    def __init__(
        self,
        session: AsyncSession,
        *,
        pending_order_lookup: PendingPlanOrderLookup | None = None,
        product_service: ProductService | None = None,
        pricing_service: PricingService | None = None,
    ):
        self.session = session
        self.repository = InsurancePlanRepository(session)
        self.product_service = product_service or ProductService(session)
        self.pricing_service = pricing_service or PricingService(session)
        self.pending_order_lookup = pending_order_lookup

    async def validate_plan_products(
        self,
        data: InsurancePlanCreate,
        *,
        for_update: bool = False,
    ) -> InsurancePlanCreate:
        """在展示确认卡前核对草稿产品与产品库的一致性，并规范名称和险种。"""
        product_ids = [item.product_id for item in data.items]
        products = await self.product_service.list_by_ids(
            product_ids, for_update=for_update
        )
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
            errors.append(
                f"以下产品已下架或不可推荐：{', '.join(map(str, inactive))}"
            )
        if mismatched:
            errors.extend(mismatched)
        if errors:
            raise InvalidPlanProductsError(
                "；".join(errors) + "。请重新查询候选产品后修正方案。"
            )

        age = _profile_age(data.insured_profile)
        if age is not None:
            eligible = await self.pricing_service.filter_age_eligible_ids(
                products, age
            )
            excluded = [p.name for p in products if p.id not in eligible]
            if excluded:
                raise InvalidPlanProductsError(
                    f"被保人年龄为 {age} 周岁，不符合以下产品的投保条件：{'、'.join(excluded)}。请按原年龄重新推荐。"
                )

        normalized_items = [
            item.model_copy(
                update={
                    "product_name": products_by_id[item.product_id].name,
                    "category": products_by_id[item.product_id].category,
                }
            )
            for item in data.items
        ]
        return data.model_copy(update={"items": normalized_items})

    async def create_plan(
        self,
        user_id: int,
        data: InsurancePlanCreate,
    ) -> UUID:
        """直接创建新方案。对话确认必须使用 create_or_get_plan_from_draft。"""
        async with db_transaction(self.session):
            validated = await self.validate_plan_products(data, for_update=True)
            plan = await self.repository.create_plan_record(
                user_id=user_id,
                data=validated,
            )
            return plan.id

    async def create_or_get_plan_from_draft(
        self,
        *,
        user_id: int,
        thread_id: UUID,
        draft_id: UUID,
        data: InsurancePlanCreate,
    ) -> UUID:
        """确认回执、方案和明细同事务提交，重放时不再校验已保存产品的在售状态。"""
        async with db_transaction(self.session):
            receipt, created = await self.repository.get_or_create_confirmation(
                user_id=user_id, thread_id=thread_id, draft_id=draft_id
            )
            if not created:
                if receipt.user_id != user_id:
                    raise InsurancePlanDraftConflictError
                if receipt.plan_id is None:
                    raise InsurancePlanNotFoundError
                return receipt.plan_id

            validated = await self.validate_plan_products(data, for_update=True)
            plan = await self.repository.create_plan_record(
                user_id=user_id, data=validated
            )
            receipt.plan_id = plan.id
            await self.session.flush()
            return plan.id

    async def _editable_plans(
        self,
        user_id: int,
        ids: list[UUID] | None,
        *,
        lock: bool,
    ) -> tuple[list[InsurancePlan], list[UUID]]:
        plans, items = await self.repository.list_plans_with_items(
            user_id, ids, lock=lock
        )
        if not plans:
            return [], []

        candidate_ids = [plan.id for plan in plans]
        protected_plan_ids = {
            item.plan_id for item in items if item.status != "uninsured"
        }
        if self.pending_order_lookup is not None:
            items_meta = [
                PlanItemOrderRef(id=item.id, plan_id=item.plan_id, product_id=item.product_id)
                for item in items
            ]
            pending = await self.pending_order_lookup.pending_orders_by_plan(
                user_id,
                candidate_ids,
                items=items_meta,
                protect_unresolved=True,
            )
            protected_plan_ids.update(pending.keys())

        editable, protected = [], []
        for plan in plans:
            if plan.status != "uninsured" or plan.id in protected_plan_ids:
                protected.append(plan.id)
            else:
                editable.append(plan)
        return editable, protected

    async def prepare_change(
        self,
        user_id: int,
        scope: InsurancePlanDelete,
        replacement: InsurancePlanCreate | None = None,
    ) -> PlanChange:
        plans, protected = await self._editable_plans(
            user_id, [scope.plan_id] if scope.plan_id else None, lock=False
        )
        if not plans:
            if protected:
                raise InsurancePlanNotDeletableError
            raise InsurancePlanNotFoundError
        original = None
        if replacement is not None:
            if scope.plan_id is None:
                raise ValueError("修改必须指定一份原方案")
            replacement = await self.validate_plan_products(replacement)
            original = await self.get_plan(user_id, scope.plan_id)
        return PlanChange(
            operation="update" if replacement else "delete",
            targets=[PlanTarget.model_validate(p) for p in plans],
            protected_count=len(protected),
            original=original,
            replacement=replacement,
        )

    async def confirm_change(
        self,
        user_id: int,
        thread_id: UUID,
        draft_id: UUID,
        change: PlanChange,
    ) -> bool:
        payload = json.dumps(change.model_dump(mode="json"), sort_keys=True)
        fingerprint = hashlib.sha256(payload.encode()).hexdigest()
        async with db_transaction(self.session):
            receipt, created = await self.repository.get_or_create_confirmation(
                user_id=user_id, thread_id=thread_id, draft_id=draft_id
            )
            if not created:
                if (
                    receipt.user_id != user_id
                    or receipt.change_fingerprint != fingerprint
                ):
                    raise InsurancePlanDraftConflictError
                return False

            versions = {target.id: target.updated_at for target in change.targets}
            plans, protected = await self._editable_plans(
                user_id, list(versions), lock=True
            )
            if (
                protected
                or len(plans) != len(change.targets)
                or any(plan.updated_at != versions[plan.id] for plan in plans)
            ):
                raise InsurancePlanNotDeletableError

            if change.operation == "delete":
                await self.repository.delete_by_ids(user_id, list(versions))
            else:
                plan = plans[0]
                data = change.replacement
                assert data is not None
                validated = await self.validate_plan_products(
                    data, for_update=True
                )
                await self.repository.replace_plan_contents(plan, validated)

            receipt.change_fingerprint = fingerprint
            await self.session.flush()
            return True

    async def delete_plan(
        self,
        user_id: int,
        data: InsurancePlanDelete,
    ) -> InsurancePlanDeleteResult:
        async with db_transaction(self.session):
            plans, protected_ids = await self._editable_plans(
                user_id, [data.plan_id] if data.plan_id else None, lock=True
            )
            if data.plan_id is not None and protected_ids:
                raise InsurancePlanNotDeletableError
            affected_plan_ids = (
                await self.repository.delete_by_ids(
                    user_id, [p.id for p in plans]
                )
                if plans
                else []
            )
            return InsurancePlanDeleteResult(
                affected_plan_ids=affected_plan_ids,
                protected_plan_ids=protected_ids,
            )

    async def delete_plan_by_id(
        self,
        user_id: int,
        plan_id: UUID,
    ) -> None:
        async with db_transaction(self.session):
            plans, protected_ids = await self._editable_plans(
                user_id, [plan_id], lock=True
            )
            if protected_ids:
                raise InsurancePlanNotDeletableError
            if not plans:
                raise InsurancePlanNotFoundError
            await self.repository.delete_by_ids(user_id, [p.id for p in plans])

    async def find_personal_profile(
        self, user_id: int
    ) -> PersonalProfileQueryResult:
        profiles = await self.repository.find_profiles(user_id=user_id)
        return PersonalProfileQueryResult(profiles=profiles)

    @staticmethod
    def _to_item_read(
        item: InsurancePlanItem,
        product: Product | None,
        pending: dict[UUID, UUID | None],
    ) -> InsurancePlanItemRead:
        resolved_status = (
            "applying"
            if item.status == "uninsured" and item.id in pending
            else item.status
        )
        return InsurancePlanItemRead(
            id=item.id,
            product_id=item.product_id,
            product_name=product.name if product else "",
            category=product.category if product else "",
            image_url=product.image_url if product else None,
            priority=item.priority,
            recommendation_reason=item.recommendation_reason,
            annual_premium_budget=item.annual_premium_budget,
            status=resolved_status,
            pending_order_id=(
                pending.get(item.id) if resolved_status == "applying" else None
            ),
        )

    async def _load_plan_reads(
        self, user_id: int, plans: list[InsurancePlan]
    ) -> list[InsurancePlanRead]:
        if not plans:
            return []
        plan_ids = [plan.id for plan in plans]
        raw_items = await self.repository.find_items_for_plans(plan_ids)
        product_ids = list({item.product_id for item in raw_items})
        products_list = await self.product_service.list_by_ids(product_ids)
        products_by_id = {p.id: p for p in products_list}

        pending: dict[UUID, dict[UUID, UUID | None]] = {}
        if self.pending_order_lookup is not None:
            items_meta = [
                PlanItemOrderRef(id=item.id, plan_id=item.plan_id, product_id=item.product_id)
                for item in raw_items
            ]
            pending = await self.pending_order_lookup.pending_orders_by_plan(
                user_id, plan_ids, items=items_meta
            )

        items_by_plan: dict[UUID, list[InsurancePlanItemRead]] = {
            pid: [] for pid in plan_ids
        }
        for item in raw_items:
            items_by_plan[item.plan_id].append(
                self._to_item_read(
                    item,
                    products_by_id.get(item.product_id),
                    pending.get(item.plan_id, {}),
                )
            )
        return [
            InsurancePlanRead(
                id=plan.id,
                plan_name=plan.plan_name,
                summary=plan.summary,
                insured_profile=plan.insured_profile,
                annual_premium_budget=plan.annual_premium_budget,
                status=(
                    "applying"
                    if plan.status == "uninsured" and plan.id in pending
                    else plan.status
                ),
                created_at=plan.created_at,
                updated_at=plan.updated_at,
                items=items_by_plan[plan.id],
            )
            for plan in plans
        ]

    async def find_plan(
        self,
        user_id: int,
    ) -> list[InsurancePlanRead]:
        plans_orm = await self.repository.find_raw(user_id)
        return await self._load_plan_reads(user_id, plans_orm)

    async def find_plan_paged(
        self, user_id: int, pagination: PaginationParams
    ) -> PageResult[InsurancePlanRead]:
        plans_orm, total = await self.repository.find_paged_raw(
            user_id, pagination
        )
        items = await self._load_plan_reads(user_id, plans_orm)
        return PageResult(
            items=items,
            page=pagination.page,
            page_size=pagination.page_size,
            total=total,
        )

    async def get_plan(
        self,
        user_id: int,
        plan_id: UUID,
    ) -> InsurancePlanRead:
        plan_orm = await self.repository.find_by_id_raw(
            user_id=user_id, plan_id=plan_id
        )
        if plan_orm is None:
            raise InsurancePlanNotFoundError
        return (await self._load_plan_reads(user_id, [plan_orm]))[0]

    async def list_insured_item_profiles(
        self, user_id: int
    ) -> list[tuple[UUID, int, object]]:
        """供保单域补齐历史已投保方案画像的受控只读接口。"""
        return await self.repository.list_insured_item_profiles(user_id)

    # ---- 供 OrderCheckoutUseCase 在统一事务内编排的领域方法 ----

    async def lock_plan_item(
        self, user_id: int, plan_id: UUID, item_id: UUID
    ) -> LockedPlanItem | None:
        return await self.repository.lock_plan_item(user_id, plan_id, item_id)

    async def lock_cancellable_item(
        self,
        user_id: int,
        *,
        plan_id: UUID | None,
        item_id: UUID | None,
        product_id: int | None,
        conflicting: bool,
    ) -> LockedPlanItem | None:
        if conflicting or not (plan_id or item_id) or product_id is None:
            return None
        if plan_id is None or item_id is None:
            found = await self.repository.find_unique_item_link(
                user_id,
                product_id=product_id,
                plan_id=plan_id,
                item_id=item_id,
            )
            if found is None:
                return None
            plan_id, item_id = found
        linked = await self.repository.lock_plan_item(user_id, plan_id, item_id)
        return linked if linked and linked.item.product_id == product_id else None
