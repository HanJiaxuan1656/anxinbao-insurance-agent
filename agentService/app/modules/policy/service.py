from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.common.schemas import PageResult, PaginationParams
from app.core.exceptions import ApplicationError
from app.modules.insurance_plan.service import InsurancePlanService

from .repository import PolicyRepository
from .schemas import PolicyRead


class PolicyNotFoundError(ApplicationError):
    status_code = 404
    code = "POLICY_NOT_FOUND"
    message = "保单不存在或不属于当前用户"


class PolicyService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repository = PolicyRepository(session)
        self.plan_service = InsurancePlanService(session)

    async def list_policies(self, user_id: int) -> list[PolicyRead]:
        await self.plan_service.backfill_insured_assets(user_id)
        return await self.repository.list_by_user(user_id)

    async def list_policies_paged(
        self, user_id: int, pagination: PaginationParams
    ) -> PageResult[PolicyRead]:
        await self.plan_service.backfill_insured_assets(user_id)
        policies, total = await self.repository.list_by_user_paged(user_id, pagination)
        return PageResult(
            items=policies,
            page=pagination.page,
            page_size=pagination.page_size,
            total=total,
        )

    async def get_policy(self, user_id: int, policy_id: UUID) -> PolicyRead:
        policy = await self.repository.find_owned(user_id, policy_id)
        if policy is None:
            raise PolicyNotFoundError
        return policy
