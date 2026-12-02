"""Schemas dedicated to authenticated operator access."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


OperatorTicketStatus = Literal[
    "open", "in_progress", "resolved", "closed", "withdrawn", "pending_representative"
]
OperatorTicketOutcome = Literal[
    "contact_no_answer",
    "follow_up_needed",
    "user_withdrew",
    "issue_resolved",
    "representative_requested",
]


class OperatorTicketStatusUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    status: Literal["in_progress"]


class OperatorTicketEventCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    outcome: OperatorTicketOutcome
    note: str | None = Field(default=None, max_length=1000)
    follow_up_at: datetime | None = None

    @field_validator("note")
    @classmethod
    def normalize_note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip()
        if not normalized:
            raise ValueError("备注不能为空；不填写时请省略该字段")
        return normalized


class OperatorTicketEventRead(BaseModel):
    id: UUID
    outcome: OperatorTicketOutcome
    note: str | None
    follow_up_at: datetime | None
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)


class OperatorHandoffTicketRead(BaseModel):
    """Full callback details, returned only from the operator API."""

    id: UUID
    thread_id: UUID
    category: str
    reason: str
    contact_name: str | None
    contact_phone: str | None
    policy_no: str | None
    preferred_time: str | None
    status: OperatorTicketStatus
    created_at: datetime
    updated_at: datetime
    events: list[OperatorTicketEventRead] = Field(default_factory=list)

    model_config = ConfigDict(from_attributes=True)
