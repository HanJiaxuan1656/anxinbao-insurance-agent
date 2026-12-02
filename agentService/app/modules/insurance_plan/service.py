from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.insurance_plan.exceptions import InsurancePlanNotFoundError
from app.modules.insurance_plan.repository import InsurancePlanRepository
from app.modules.insurance_plan.schemas import (
    InsurancePlanDelete,
    InsurancePlanDeleteResult,
    InsurancePlanCreate,
    InsurancePlanItemRead,
    InsurancePlanRead,
    PersonalProfileQueryResult,
)


class InsurancePlanService:
    def __init__(self, session: AsyncSession):
        self.session = session
        self.repository = InsurancePlanRepository(session)

    async def prepare_draft(self, data: InsurancePlanCreate) -> InsurancePlanCreate:
        """Resolve product metadata before presenting a draft for confirmation."""
        products = await self.repository.find_valid_products(
            [item.product_id for item in data.items]
        )
        return InsurancePlanCreate.model_validate({
            **data.model_dump(),
            "items": [
                {
                    **item.model_dump(),
                    "product_name": products[item.product_id].name,
                    "category": products[item.product_id].category,
                }
                for item in data.items
            ],
        })

    async def create_plan(
        self,
        user_id: int,
        data: InsurancePlanCreate,
    ) -> UUID:
        try:
            plan = await self.repository.create(
                user_id=user_id,
                data=data,
            )
            await self.session.commit()
            return plan.id
        except Exception:
            await self.session.rollback()
            raise

    async def delete_plan(
        self,
        user_id: int,
        data: InsurancePlanDelete,
    ) -> InsurancePlanDeleteResult:
        try:
            affected_plan_ids = await self.repository.delete(user_id, data)
            result = InsurancePlanDeleteResult(
                affected_plan_ids=affected_plan_ids
            )
            await self.session.commit()
            return result
        except Exception:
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

    async def get_plan(
        self,
        user_id: int,
        plan_id: UUID,
    ) -> InsurancePlanRead:
        plan = await self.repository.find_by_id(user_id=user_id, plan_id=plan_id)
        if plan is None:
            raise InsurancePlanNotFoundError
        return plan

    async def mark_item_insured(
        self,
        user_id: int,
        plan_id: UUID,
        item_id: UUID,
    ) -> InsurancePlanItemRead:
        try:
            item = await self.repository.mark_item_insured(
                user_id=user_id,
                plan_id=plan_id,
                item_id=item_id,
            )
            await self.session.commit()
            return item
        except Exception:
            await self.session.rollback()
            raise
