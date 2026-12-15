from datetime import datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, Field

from app.common.schemas import BaseSchema

PricingMode = Literal[
    "table",
    "mock_adapter",
    "demo_formula",
    "insurer_api",
    "local_fallback",
]
PricingSchemaSource = Literal["configured", "category_default"]
PricingFieldType = Literal["plan_select", "integer", "select", "money"]


class PricingFieldOption(BaseModel):
    value: str | int | float
    label: str
    description: str | None = None


class PricingField(BaseModel):
    key: str
    label: str
    type: PricingFieldType
    required: bool = True
    min: int | float | None = None
    max: int | float | None = None
    options: list[Any] | None = None
    options_ref: str | None = None
    default: Any = None


class PricingSchemaRead(BaseSchema):
    product_id: int
    product_name: str
    category: str
    health_disclosure_required: bool = True
    guardian_required: bool = False
    insurer: str
    scenario: str = "premium_by_coverage"
    schema_id: UUID | None = None
    schema_version: str
    source: PricingSchemaSource
    title: str
    fields: list[PricingField]
    plan_options: list[PricingFieldOption] = Field(default_factory=list)
    rules: list[dict[str, Any]] = Field(default_factory=list)
    default_answers: dict[str, Any] = Field(default_factory=dict)


class QuoteCreate(BaseModel):
    product_id: int = Field(gt=0, description="要试算的保险产品 ID")
    scenario: str = Field(default="premium_by_coverage", min_length=1, max_length=80)
    answers: dict[str, Any] = Field(
        default_factory=dict,
        description="按试算表单字段 key 填写的参数字典",
    )


class QuoteBreakdownItem(BaseModel):
    label: str
    value: str
    factor: float | None = None
    amount: Decimal | None = None


class PremiumQuoteRead(BaseSchema):
    id: UUID
    product_id: int
    product_name: str
    category: str
    health_disclosure_required: bool = True
    guardian_required: bool = False
    insurer: str
    pricing_mode: PricingMode
    schema_version: str | None = None
    total_premium: Decimal
    currency: str = "CNY"
    answers: dict[str, Any]
    breakdown: list[QuoteBreakdownItem] = Field(default_factory=list)
    mode_description: str
    notes: list[str] = Field(default_factory=list)
    expires_at: datetime
    created_at: datetime
    expired: bool = False
