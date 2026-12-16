from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import AliasChoices, AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, field_validator

CLAIM_EDITABLE_FIELDS: tuple[str, ...] = (
    "policy_id",
    "amount",
    "incident_at",
    "description",
)

_CLAIM_FIELD_LABELS: dict[str, str] = {
    "policy_id": "关联保单",
    "amount": "申请理赔金额",
    "incident_at": "出险时间",
    "description": "出险及理赔说明",
}


def _normalize_optional_amount(value: Any) -> Any:
    if value is None:
        return None
    if isinstance(value, str):
        stripped = value.strip()
        return stripped or None
    return value


class ClaimCreate(BaseModel):
    """提交理赔申请请求"""

    policy_id: UUID
    incident_at: AwareDatetime | None = Field(default=None, description="出险时间，含时区。已到期保单补报时必填")
    amount: Decimal | None = Field(
        default=None, ge=Decimal("0"), max_digits=14, decimal_places=2,
        validation_alias=AliasChoices("amount", "requested_amount"),
    )
    description: str = Field(min_length=2, max_length=1000)

    @field_validator("amount", mode="before")
    @classmethod
    def normalize_amount(cls, value: Any) -> Any:
        return _normalize_optional_amount(value)

    @field_validator("description", mode="before")
    @classmethod
    def normalize_description(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value


class DirectClaimCreate(ClaimCreate):
    """个人中心每次新报案生成一个编号，重试复用原编号。"""

    client_request_id: UUID


class ClaimDraft(ClaimCreate):
    """智能理赔对话草稿（供工具提交与确认卡片展示使用）。"""

    policy_number: str | None = None
    product_name: str | None = None
    insurer: str | None = None
    claim_type: str | None = None


def merge_claim_payload(
    base_claim: dict[str, Any] | None,
    override: dict[str, Any] | None = None,
) -> ClaimCreate:
    """将基础理赔草稿与卡片内编辑字段按白名单合并并执行统一校验。"""
    merged: dict[str, Any] = {}
    for source in (base_claim, override):
        if isinstance(source, dict):
            for key in CLAIM_EDITABLE_FIELDS:
                if key in source:
                    merged[key] = source[key]
    return ClaimCreate.model_validate(merged)


def format_claim_validation_error(error: ValidationError) -> str:
    """将理赔草稿校验异常转换为可读的中文字段错误提示。"""
    parts: list[str] = []
    for item in error.errors():
        loc = item.get("loc") or ()
        field_key = str(loc[0]) if loc else ""
        label = _CLAIM_FIELD_LABELS.get(field_key, field_key or "理赔信息")
        err_type = item.get("type", "")
        msg = str(item.get("msg", "格式无效")).removeprefix("Value error, ")
        if err_type in ("missing", "string_type"):
            parts.append(f"{label}不能为空")
        elif err_type == "string_too_short":
            parts.append(f"{label}至少需要 2 个字")
        elif err_type == "uuid_parsing":
            parts.append(f"{label}格式无效")
        else:
            parts.append(f"{label}无效（{msg}）")
    return "；".join(dict.fromkeys(parts)) or "理赔申请信息不完整或格式有误"


class ClaimRead(BaseModel):
    """理赔记录读取模型"""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    policy_id: UUID | None = None
    policy_number: str | None = None
    product_id: int | None = None
    product_name: str | None = None
    insurer: str | None = None
    claim_number: str | None = None
    claim_type: str
    requested_amount: Decimal | None = None
    approved_amount: Decimal | None = None
    amount: Decimal | None = None  # 兼容旧版列表
    incident_at: datetime | None = None
    description: str | None = None
    status: str
    review_note: str | None = None
    submitted_at: datetime
    reviewed_at: datetime | None = None
    updated_at: datetime
