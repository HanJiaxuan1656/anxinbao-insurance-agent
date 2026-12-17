from datetime import date, datetime
from decimal import Decimal
import re
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.modules.policy.schemas import PolicyRead
from app.modules.pricing.terms import BUSINESS_TZ

_PHONE_RE = re.compile(r"^1[3-9]\d{9}$")
_ID_NO_RE = re.compile(r"^[0-9A-Za-z]{6,24}$")
_CN_ID_18_RE = re.compile(r"^\d{17}[\dXx]$")


def _clean_text(value: str, *, field_label: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise ValueError(f"{field_label}不能为空")
    return cleaned


def _validate_id_no(value: str, *, field_label: str) -> str:
    cleaned = value.strip().upper()
    if not _ID_NO_RE.fullmatch(cleaned):
        raise ValueError(f"{field_label}格式无效，请输入 6-24 位有效证件号")
    if len(cleaned) == 18 and cleaned[:17].isdigit() and not _CN_ID_18_RE.fullmatch(cleaned):
        raise ValueError(f"{field_label}格式无效")
    return cleaned


def _validate_phone(value: str, *, field_label: str) -> str:
    cleaned = re.sub(r"[\s-]+", "", value.strip())
    if not _PHONE_RE.fullmatch(cleaned):
        raise ValueError(f"{field_label}格式无效，请输入 11 位中国大陆手机号")
    return cleaned


class HealthDisclosureInput(BaseModel):
    has_abnormal: bool | None = Field(default=None, strict=True)
    abnormal_items: list[str] = Field(default_factory=list, max_length=20)
    note: str | None = Field(default=None, max_length=500)


class ApplicantPartyInput(BaseModel):
    name: str = Field(min_length=2, max_length=40)
    id_no: str = Field(min_length=6, max_length=24)
    phone: str = Field(min_length=11, max_length=20)

    @field_validator("name")
    @classmethod
    def check_name(cls, v: str) -> str:
        return _clean_text(v, field_label="投保人姓名")

    @field_validator("id_no")
    @classmethod
    def check_id_no(cls, v: str) -> str:
        return _validate_id_no(v, field_label="投保人证件号")

    @field_validator("phone")
    @classmethod
    def check_phone(cls, v: str) -> str:
        return _validate_phone(v, field_label="投保人手机号")


class InsuredPartyInput(BaseModel):
    relation_to_holder: Literal["self", "spouse", "child", "parent"] = "self"
    name: str = Field(min_length=2, max_length=40)
    id_no: str = Field(min_length=6, max_length=24)
    phone: str = Field(min_length=11, max_length=20)
    birth_date: date | None = None
    gender: Literal["male", "female"] | None = None

    @field_validator("name")
    @classmethod
    def check_name(cls, v: str) -> str:
        return _clean_text(v, field_label="被保人姓名")

    @field_validator("id_no")
    @classmethod
    def check_id_no(cls, v: str) -> str:
        return _validate_id_no(v, field_label="被保人证件号")

    @field_validator("phone")
    @classmethod
    def check_phone(cls, v: str) -> str:
        return _validate_phone(v, field_label="被保人联系电话")

    @model_validator(mode="after")
    def check_birth_date_requirement(self):
        if self.birth_date is not None and self.birth_date > datetime.now(BUSINESS_TZ).date():
            raise ValueError("被保人出生日期不能晚于当前日期")
        if not _CN_ID_18_RE.fullmatch(self.id_no) and self.birth_date is None:
            raise ValueError("非 18 位居民身份证请提供被保人出生日期")
        return self


class BeneficiaryInput(BaseModel):
    type: Literal["legal", "designated"] = "legal"
    name: str | None = Field(default=None, max_length=40)
    relation: str | None = Field(default=None, max_length=30)
    ratio: int | None = Field(default=None, ge=1, le=100)

    @model_validator(mode="after")
    def check_designated(self):
        if self.type == "designated":
            if not self.name or not self.name.strip():
                raise ValueError("选择指定受益人时请填写受益人姓名")
            if not self.relation or not self.relation.strip():
                raise ValueError("选择指定受益人时请填写与被保人关系")
            if self.ratio is None:
                self.ratio = 100
            self.name = self.name.strip()
            self.relation = self.relation.strip()
        else:
            self.name = None
            self.relation = None
            self.ratio = None
        return self


class OrderCreate(BaseModel):
    """提交投保单与核保校验，创建待支付订单。"""

    quote_id: UUID
    plan_id: UUID | None = None
    plan_item_id: UUID | None = None
    client_request_id: str | None = Field(default=None, min_length=4, max_length=80)
    disclosures_accepted: bool = False
    health_disclosure: HealthDisclosureInput = Field(default_factory=HealthDisclosureInput)
    holder: ApplicantPartyInput
    insured: InsuredPartyInput
    beneficiary: BeneficiaryInput = Field(default_factory=BeneficiaryInput)

    @model_validator(mode="after")
    def check_plan_pair(self):
        if bool(self.plan_id) != bool(self.plan_item_id):
            raise ValueError("plan_id 与 plan_item_id 必须同时提供或同时为空")
        return self


class OrderRead(BaseModel):
    """用户订单读取模型"""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    thread_id: UUID | None = None
    order_number: str
    confirmation_id: str | None = None
    items: list[dict[str, Any]] = Field(default_factory=list)
    quote_ids: list[UUID] = Field(default_factory=list)
    total_premium: Decimal
    recommendation_snapshot: dict[str, Any] | None = None
    status: str
    created_at: datetime
    updated_at: datetime

    # 损坏的历史快照仍可查看和取消。仅清理响应，支付校验读取数据库原值。
    @field_validator("items", mode="before")
    @classmethod
    def readable_items(cls, value: Any) -> list[dict[str, Any]]:
        return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []

    @field_validator("recommendation_snapshot", mode="before")
    @classmethod
    def readable_snapshot(cls, value: Any) -> dict[str, Any] | None:
        return value if isinstance(value, dict) else None


class OrderPaymentResult(BaseModel):
    """模拟支付确认并签发保单的返回结果。"""

    order: OrderRead
    policy: PolicyRead
