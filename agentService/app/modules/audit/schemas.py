"""工作台操作员上下文与审计日志契约。"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict


@dataclass(frozen=True)
class AgentOperator:
    """工作台操作员身份上下文，兼容共享密钥与 RBAC 角色用户。"""

    operator_type: Literal["agent_key", "user_role"] = "agent_key"
    operator_id: int | None = None
    operator_name: str = "shared_agent_key"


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
