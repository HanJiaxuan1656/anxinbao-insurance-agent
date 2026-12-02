from datetime import datetime, timezone
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


def _strip(value: Any) -> Any:
    return value.strip() if isinstance(value, str) else value


def _strip_optional(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip()
        return value or None
    return value


def mask_phone(value: str | None) -> str | None:
    """Keep only a contactable shape while hiding the middle digits."""
    if value is None:
        return None
    text = str(value).strip()
    if len(text) <= 4:
        return "*" * len(text)
    if len(text) <= 7:
        return text[:2] + "*" * (len(text) - 2)
    return text[:3] + "*" * (len(text) - 7) + text[-4:]


def mask_policy_no(value: str | None) -> str | None:
    """Mask the middle alphanumeric policy characters and retain separators."""
    if value is None:
        return None
    text = str(value).strip()
    positions = [index for index, char in enumerate(text) if char.isalnum()]
    if len(positions) <= 7:
        keep = set()
    else:
        keep = set(positions[:3] + positions[-4:])
    return "".join(
        char if (not char.isalnum() or index in keep) else "*"
        for index, char in enumerate(text)
    )


class HandoffTicketCreate(BaseModel):
    """Validated handoff ticket data collected before confirmation."""

    category: str = Field(min_length=1, max_length=50)
    reason: str = Field(min_length=1, max_length=2000)
    contact_name: str | None = Field(default=None, max_length=100)
    contact_phone: str = Field(min_length=6, max_length=40)
    policy_no: str | None = Field(default=None, max_length=80)
    preferred_time: str | None = Field(default=None, max_length=100)

    @field_validator("category", "reason", mode="before")
    @classmethod
    def normalize_required_text(cls, value: Any) -> Any:
        return _strip(value)

    @field_validator(
        "contact_name", "contact_phone", "policy_no", "preferred_time", mode="before"
    )
    @classmethod
    def normalize_optional_text(cls, value: Any) -> Any:
        return _strip_optional(value)

    @field_validator("contact_phone")
    @classmethod
    def validate_phone(cls, value: str | None) -> str | None:
        if value is None:
            return value
        digits = sum(char.isdigit() for char in value)
        if digits < 6 or digits > 20 or any(
            not (char.isdigit() or char in "+-() ") for char in value
        ):
            raise ValueError("contact_phone 格式无效")
        return value

    @field_validator("policy_no")
    @classmethod
    def validate_policy_no(cls, value: str | None) -> str | None:
        if value is None:
            return value
        if not any(char.isalnum() for char in value) or any(
            not (char.isalnum() or char in "-_/") for char in value
        ):
            raise ValueError("policy_no 格式无效")
        return value


class HandoffTicketApprovalDecision(BaseModel):
    """An approval references the current server draft; it carries no ticket data."""

    model_config = ConfigDict(extra="forbid")
    type: Literal["human_handoff_confirmation"]
    action: Literal["approve"]
    draft_id: str = Field(min_length=1, max_length=64)


class HandoffTicketApproval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    thread_id: UUID
    decision: HandoffTicketApprovalDecision


class HandoffTicketRead(BaseModel):
    """Public ticket representation; contact and policy values are masked."""

    id: UUID
    thread_id: UUID
    category: str
    reason: str
    contact_name: str | None
    contact_phone: str | None
    policy_no: str | None
    preferred_time: str | None
    status: str
    created_at: datetime
    updated_at: datetime
    model_config = ConfigDict(from_attributes=True)

    @classmethod
    def from_ticket(cls, ticket: Any) -> "HandoffTicketRead":
        now = datetime.now(timezone.utc)
        return cls(
            id=ticket.id,
            thread_id=ticket.thread_id,
            category=ticket.category,
            reason=ticket.reason,
            contact_name=ticket.contact_name,
            contact_phone=mask_phone(ticket.contact_phone),
            policy_no=mask_policy_no(ticket.policy_no),
            preferred_time=ticket.preferred_time,
            status=ticket.status,
            created_at=ticket.created_at or now,
            updated_at=ticket.updated_at or now,
        )
