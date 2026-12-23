"""工作台操作员上下文与审计日志契约。"""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.common.operator import AgentOperator

__all__ = ["AgentAuditLogRead", "AgentOperator"]


class AgentAuditLogRead(BaseModel):
    """审计流水只读响应结构。"""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    entity_type: str
    entity_id: UUID
    action: str
    operator_type: str
    operator_id: int | None
    operator_name: str
    before_state: dict[str, Any]
    after_state: dict[str, Any]
    note: str | None
    created_at: datetime
