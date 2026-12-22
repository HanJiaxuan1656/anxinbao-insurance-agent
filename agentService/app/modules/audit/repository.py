"""工作台审计日志仓储。"""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import AgentAuditLog


class AgentAuditRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def append(self, log: AgentAuditLog) -> AgentAuditLog:
        self.session.add(log)
        await self.session.flush()
        return log

    async def list_for_entity(
        self,
        entity_type: str,
        entity_id: UUID,
        *,
        limit: int = 50,
    ) -> list[AgentAuditLog]:
        rows = await self.session.scalars(
            select(AgentAuditLog)
            .where(
                AgentAuditLog.entity_type == entity_type,
                AgentAuditLog.entity_id == entity_id,
            )
            .order_by(AgentAuditLog.created_at.desc(), AgentAuditLog.id.desc())
            .limit(limit)
        )
        return list(rows.all())
