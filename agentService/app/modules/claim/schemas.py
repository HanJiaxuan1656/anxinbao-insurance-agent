from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ClaimCreate(BaseModel):
    """提交理赔演示申请请求"""

    policy_id: UUID
    amount: Decimal | None = Field(
        default=None, ge=Decimal("0"), max_digits=14, decimal_places=2
    )
    description: str = Field(min_length=2, max_length=1000)

    @field_validator("description", mode="before")
    @classmethod
    def normalize_description(cls, value: Any) -> Any:
        return value.strip() if isinstance(value, str) else value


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
    amount: Decimal | None = None
    description: str | None = None
    status: str
    submitted_at: datetime
    updated_at: datetime
