"""工作台审计服务。"""

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from .models import AgentAuditLog, generate_monotonic_audit_id
from .repository import AgentAuditRepository
from .schemas import AgentAuditLogRead, AgentOperator


class AgentAuditService:
    """记录并查询后台工作台操作审计流水。"""

    def __init__(self, session: AsyncSession) -> None:
        self.session = session
        self.repository = AgentAuditRepository(session)

    async def record(
        self,
        *,
        entity_type: str,
        entity_id: UUID,
        action: str,
        operator: AgentOperator,
        before_state: dict[str, Any],
        after_state: dict[str, Any],
        note: str | None = None,
    ) -> AgentAuditLog:
        log = AgentAuditLog(
            id=generate_monotonic_audit_id(),
            entity_type=entity_type,
            entity_id=entity_id,
            action=action,
            operator_type=operator.operator_type,
            operator_id=operator.operator_id,
            operator_name=operator.operator_name,
            before_state=before_state,
            after_state=after_state,
            note=note,
        )
        return await self.repository.append(log)

    async def list_for_entity(
        self,
        entity_type: str,
        entity_id: UUID,
        *,
        limit: int = 50,
    ) -> list[AgentAuditLogRead]:
        logs = await self.repository.list_for_entity(
            entity_type, entity_id, limit=limit
        )
        return [AgentAuditLogRead.model_validate(item) for item in logs]
