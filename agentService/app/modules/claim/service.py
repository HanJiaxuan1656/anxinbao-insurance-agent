from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ApplicationError
from app.modules.policy.repository import PolicyRepository
from app.modules.policy.service import PolicyNotFoundError

from .repository import ClaimRepository
from .schemas import ClaimCreate, ClaimRead


class ClaimNotFoundError(ApplicationError):
    status_code = 404
    code = "CLAIM_NOT_FOUND"
    message = "理赔记录不存在或不属于当前用户"


class PolicyNotClaimableError(ApplicationError):
    status_code = 409
    code = "POLICY_NOT_CLAIMABLE"
    message = "仅保障中的有效保单支持发起理赔申请"


class ClaimService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repository = ClaimRepository(session)
        self.policy_repository = PolicyRepository(session)

    async def list_claims(self, user_id: int) -> list[ClaimRead]:
        return await self.repository.list_by_user(user_id)

    async def get_claim(self, user_id: int, claim_id: UUID) -> ClaimRead:
        claim = await self.repository.find_owned(user_id, claim_id)
        if claim is None:
            raise ClaimNotFoundError
        return claim

    async def create_claim(self, user_id: int, data: ClaimCreate) -> ClaimRead:
        owned = await self.policy_repository.find_owned_orm(user_id, data.policy_id)
        if owned is None:
            raise PolicyNotFoundError
        policy, product = owned
        if policy.status != "active":
            raise PolicyNotClaimableError

        try:
            created = await self.repository.create_for_policy(
                user_id=user_id,
                policy=policy,
                product=product,
                amount=data.amount,
                description=data.description,
            )
            await self.session.commit()
            return created
        except Exception:
            await self.session.rollback()
            raise
