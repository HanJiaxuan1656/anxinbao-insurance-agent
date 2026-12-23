"""跨模块共享的操作员身份上下文契约。"""

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class AgentOperator:
    """工作台操作员身份上下文，兼容共享密钥与 RBAC 角色用户。"""

    operator_type: Literal["agent_key", "user_role"] = "agent_key"
    operator_id: int | None = None
    operator_name: str = "shared_agent_key"
