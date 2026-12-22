from collections.abc import Iterable
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.common.pagination import LEGACY_LIST_LIMIT, paginate_scalars
from app.common.schemas import PaginationParams

from .models import Policy


class PolicyRepository:
    """保单单表仓储，不直接跨表 JOIN 或访问其他模块私有模型。"""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def list_by_user(self, user_id: int) -> list[Policy]:
        rows = await self.session.scalars(
            select(Policy)
            .where(Policy.user_id == user_id)
            .order_by(Policy.effective_at.desc(), Policy.created_at.desc(), Policy.id.desc())
            .limit(LEGACY_LIST_LIMIT)
        )
        return list(rows.all())

    async def list_by_user_paged(
        self, user_id: int, pagination: PaginationParams
    ) -> tuple[list[Policy], int]:
        statement = (
            select(Policy)
            .where(Policy.user_id == user_id)
            .order_by(Policy.effective_at.desc(), Policy.created_at.desc(), Policy.id.desc())
        )
        return await paginate_scalars(self.session, statement, pagination)

    async def find_owned(self, user_id: int, policy_id: UUID) -> Policy | None:
        return await self.session.scalar(
            select(Policy).where(Policy.id == policy_id, Policy.user_id == user_id)
        )

    async def find_by_ids(self, policy_ids: Iterable[UUID]) -> dict[UUID, Policy]:
        ids = {pid for pid in policy_ids if pid is not None}
        if not ids:
            return {}
        rows = await self.session.scalars(select(Policy).where(Policy.id.in_(ids)))
        return {policy.id: policy for policy in rows}

    async def find_by_application_no(
        self, user_id: int, application_no: str
    ) -> Policy | None:
        return await self.session.scalar(
            select(Policy).where(
                Policy.user_id == user_id,
                Policy.application_no == application_no,
            )
        )

    async def create(self, policy: Policy) -> Policy:
        self.session.add(policy)
        await self.session.flush()
        return policy
