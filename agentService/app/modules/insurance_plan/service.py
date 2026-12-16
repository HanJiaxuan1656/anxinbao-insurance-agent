import hashlib
import json
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.common.schemas import PageResult, PaginationParams
from app.modules.insurance_plan.exceptions import (
    InsurancePlanDraftConflictError,
    InsurancePlanNotDeletableError,
    InsurancePlanNotFoundError,
)
from app.modules.insurance_plan.repository import InsurancePlanRepository
from app.modules.insurance_plan.schemas import (
    InsurancePlanDelete,
    InsurancePlanDeleteResult,
    InsurancePlanCreate,
    InsurancePlanRead,
    PersonalProfileQueryResult,
    PlanChange,
    PlanTarget,
)


class InsurancePlanService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.repository = InsurancePlanRepository(session)

    async def validate_plan_products(
        self,
        data: InsurancePlanCreate,
    ) -> InsurancePlanCreate:
        """在展示确认卡前核对草稿产品与产品库的一致性，并规范名称和险种。"""
        products_by_id = await self.repository.validate_products(
            data, for_update=False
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
        try:
            plan = await self.repository.create(
                user_id=user_id,
                data=data,
            )
            await self.session.commit()
            return plan.id
        except BaseException:
            await self.session.rollback()
            raise

    async def create_or_get_plan_from_draft(
        self,
        *,
        user_id: int,
        thread_id: UUID,
        draft_id: UUID,
        data: InsurancePlanCreate,
    ) -> UUID:
        """确认回执、方案和明细同事务提交，重放时不再校验已保存产品的在售状态。"""
        async with self.session.begin():
            receipt, created = await self.repository.get_or_create_confirmation(
                user_id=user_id, thread_id=thread_id, draft_id=draft_id
            )
            if not created:
                if receipt.user_id != user_id:
                    raise InsurancePlanDraftConflictError
                if receipt.plan_id is None:
                    raise InsurancePlanNotFoundError
                return receipt.plan_id

            plan = await self.repository.create(user_id=user_id, data=data)
            receipt.plan_id = plan.id
            return plan.id

    async def prepare_change(
        self, user_id: int, scope: InsurancePlanDelete, replacement: InsurancePlanCreate | None = None,
    ) -> PlanChange:
        plans, protected = await self.repository.editable_plans(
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
            protected_count=len(protected), original=original, replacement=replacement,
        )

    async def confirm_change(
        self, user_id: int, thread_id: UUID, draft_id: UUID, change: PlanChange,
    ) -> bool:
        payload = json.dumps(change.model_dump(mode="json"), sort_keys=True)
        fingerprint = hashlib.sha256(payload.encode()).hexdigest()
        async with self.session.begin():
            receipt, created = await self.repository.get_or_create_confirmation(
                user_id=user_id, thread_id=thread_id, draft_id=draft_id
            )
            if not created:
                if receipt.user_id != user_id or receipt.change_fingerprint != fingerprint:
                    raise InsurancePlanDraftConflictError
                return False
            await self.repository.apply_change(user_id, change)
            receipt.change_fingerprint = fingerprint
            return True

    async def delete_plan(
        self,
        user_id: int,
        data: InsurancePlanDelete,
    ) -> InsurancePlanDeleteResult:
        try:
            affected_plan_ids, protected_plan_ids = await self.repository.delete(
                user_id, data
            )
            result = InsurancePlanDeleteResult(
                affected_plan_ids=affected_plan_ids,
                protected_plan_ids=protected_plan_ids,
            )
            await self.session.commit()
            return result
        except BaseException:
            await self.session.rollback()
            raise

    async def delete_plan_by_id(
        self,
        user_id: int,
        plan_id: UUID,
    ) -> None:
        try:
            await self.repository.delete(
                user_id,
                InsurancePlanDelete(plan_id=plan_id),
                require_found=True,
            )
            await self.session.commit()
        except BaseException:
            await self.session.rollback()
            raise

    async def find_personal_profile(self, user_id: int) -> PersonalProfileQueryResult:
        profiles = await self.repository.find_profiles(user_id=user_id)
        return PersonalProfileQueryResult(profiles=profiles)

    async def find_plan(
        self,
        user_id: int,
    ) -> list[InsurancePlanRead]:
        return await self.repository.find(user_id=user_id)

    async def find_plan_paged(
        self, user_id: int, pagination: PaginationParams
    ) -> PageResult[InsurancePlanRead]:
        plans, total = await self.repository.find_paged(user_id, pagination)
        return PageResult(
            items=plans,
            page=pagination.page,
            page_size=pagination.page_size,
            total=total,
        )

    async def get_plan(
        self,
        user_id: int,
        plan_id: UUID,
    ) -> InsurancePlanRead:
        plan = await self.repository.find_by_id(user_id=user_id, plan_id=plan_id)
        if plan is None:
            raise InsurancePlanNotFoundError
        return plan
