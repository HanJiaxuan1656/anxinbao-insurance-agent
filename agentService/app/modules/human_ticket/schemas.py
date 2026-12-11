from datetime import datetime, timezone
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator


HANDOFF_CATEGORIES: tuple[str, ...] = (
    "理赔咨询",
    "核保与健康告知",
    "退保与保单变更",
    "投诉与纠纷",
    "产品与方案咨询",
    "其他人工服务",
)

HANDOFF_EDITABLE_FIELDS: tuple[str, ...] = (
    "category",
    "reason",
    "contact_name",
    "contact_phone",
    "policy_no",
    "preferred_time",
)

_HANDOFF_FIELD_LABELS: dict[str, str] = {
    "category": "咨询类型",
    "reason": "遇到的问题",
    "contact_name": "联系姓名",
    "contact_phone": "联系电话",
    "policy_no": "关联保单号",
    "preferred_time": "方便联系时间",
}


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
    if len(positions) <= 4:
        keep = set(positions)
    else:
        keep = set(positions[:3] + positions[-4:])
    return "".join(
        char if (not char.isalnum() or index in keep) else "*"
        for index, char in enumerate(text)
    )


class HandoffTicketDraft(BaseModel):
    """转人工工单草稿数据（Agent 工具与确认卡片共用）。"""

    category: str = Field(min_length=1, max_length=50)
    reason: str = Field(
        min_length=1,
        max_length=2000,
        description="以用户第一人称口吻描述的具体问题或诉求，禁止第三人称转述",
    )
    contact_name: str = Field(min_length=1, max_length=100)
    contact_phone: str = Field(min_length=6, max_length=40)
    policy_no: str | None = Field(default=None, max_length=80)
    preferred_time: str | None = Field(default=None, max_length=100)

    @field_validator("category", "reason", "contact_name", "contact_phone", mode="before")
    @classmethod
    def normalize_required_text(cls, value: Any) -> Any:
        return _strip(value)

    @field_validator("policy_no", "preferred_time", mode="before")
    @classmethod
    def normalize_optional_text(cls, value: Any) -> Any:
        return _strip_optional(value)

    @field_validator("contact_phone")
    @classmethod
    def validate_phone(cls, value: str) -> str:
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


class HandoffTicketCreate(HandoffTicketDraft):
    """HTTP 建单与落库前的最终工单请求载荷。"""

    # These optional fields make the HTTP endpoint tolerant of a JSON envelope;
    # the service still receives thread_id/draft_id as explicit server arguments.
    thread_id: UUID | None = Field(default=None, exclude=True)
    draft_id: UUID | None = Field(default=None, exclude=True)


def merge_handoff_payload(
    base_ticket: dict[str, Any] | None,
    override: dict[str, Any] | None = None,
) -> HandoffTicketCreate:
    """将基础工单草稿与用户卡片内补充/编辑字段合并并执行统一校验。"""
    merged: dict[str, Any] = {}
    for source in (base_ticket, override):
        if isinstance(source, dict):
            for key in HANDOFF_EDITABLE_FIELDS:
                if key in source:
                    merged[key] = source[key]
    return HandoffTicketCreate.model_validate(merged)


def format_handoff_validation_error(error: ValidationError) -> str:
    """将工单校验异常转换为可读的中文字段错误提示。"""
    parts: list[str] = []
    for item in error.errors():
        loc = item.get("loc") or ()
        field_key = str(loc[0]) if loc else ""
        label = _HANDOFF_FIELD_LABELS.get(field_key, field_key or "工单信息")
        err_type = item.get("type", "")
        msg = str(item.get("msg", "格式无效")).removeprefix("Value error, ")
        if err_type in ("missing", "string_type"):
            parts.append(f"{label}不能为空")
        elif err_type == "string_too_short":
            parts.append(f"{label}长度不足")
        else:
            parts.append(f"{label}无效（{msg}）")
    return "；".join(parts) if parts else "人工工单信息校验失败"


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
    handler_note: str | None = None
    handled_at: datetime | None = None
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
            handler_note=getattr(ticket, "handler_note", None),
            handled_at=getattr(ticket, "handled_at", None),
            created_at=ticket.created_at or now,
            updated_at=ticket.updated_at or now,
        )
