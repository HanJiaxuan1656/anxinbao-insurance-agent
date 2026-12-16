"""客服工作台专用的工单契约。

与 HandoffTicketRead 物理隔离：用户侧一律脱敏，本模块仅在通过
X-Agent-Key 校验的独立路由中返回完整联系方式，供客服回电与核单使用。
"""

from datetime import datetime, timezone
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


AgentTicketStatus = Literal[
    "open",
    "in_progress",
    "unreachable",
    "escalated",
    "resolved",
    "closed",
]

AGENT_TICKET_STATUSES: tuple[str, ...] = (
    "open",
    "in_progress",
    "unreachable",
    "escalated",
    "resolved",
    "closed",
)

AGENT_TICKET_STATUS_LABELS: dict[str, str] = {
    "open": "待受理",
    "in_progress": "处理中",
    "unreachable": "电话未接通",
    "escalated": "未解决·向上反馈",
    "resolved": "已解决",
    "closed": "已关闭",
}


class AgentTicketRead(BaseModel):
    """客服侧工单视图：联系方式与保单号不脱敏。"""

    id: UUID
    thread_id: UUID
    user_id: int
    category: str
    reason: str
    contact_name: str | None
    contact_phone: str | None
    policy_no: str | None
    preferred_time: str | None
    status: str
    handler_note: str | None
    handled_at: datetime | None
    created_at: datetime
    updated_at: datetime
    model_config = ConfigDict(from_attributes=True)

    @classmethod
    def from_ticket(cls, ticket: Any) -> "AgentTicketRead":
        now = datetime.now(timezone.utc)
        return cls(
            id=ticket.id,
            thread_id=ticket.thread_id,
            user_id=ticket.user_id,
            category=ticket.category,
            reason=ticket.reason,
            contact_name=ticket.contact_name,
            contact_phone=ticket.contact_phone,
            policy_no=ticket.policy_no,
            preferred_time=ticket.preferred_time,
            status=ticket.status,
            handler_note=getattr(ticket, "handler_note", None),
            handled_at=getattr(ticket, "handled_at", None),
            created_at=ticket.created_at or now,
            updated_at=ticket.updated_at or now,
        )


class AgentTicketUpdate(BaseModel):
    """客服提交的处理结果。允许任意状态互改，不做严格状态机。"""

    status: AgentTicketStatus
    expected_updated_at: datetime
    handler_note: str | None = Field(default=None, max_length=2000)

    @field_validator("handler_note", mode="before")
    @classmethod
    def normalize_note(cls, value: Any) -> Any:
        if value is None:
            return None
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value

    @model_validator(mode="after")
    def require_note_for_escalation(self) -> "AgentTicketUpdate":
        if self.status == "escalated" and not self.handler_note:
            raise ValueError("向上反馈必须填写处理备注/反馈内容")
        return self
