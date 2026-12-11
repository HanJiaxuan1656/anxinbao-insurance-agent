from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict


class PolicyRead(BaseModel):
    """用户保单读取模型"""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    product_id: int
    product_name: str
    category: str
    insurer: str
    image_url: str | None = None
    clause_name: str | None = None
    policy_number: str
    application_no: str | None = None
    status: str
    effective_at: datetime
    expires_at: datetime | None = None
    holder_name: str | None = None
    insured_name: str | None = None
    insured_id_no_masked: str | None = None
    insured_phone: str | None = None
    coverage_amount: Decimal | None = None
    premium_amount: Decimal | None = None
    payment_frequency: str | None = None
    beneficiary: dict[str, Any] | None = None
    policy_snapshot: dict[str, Any] | None = None
    coverage_snapshot: dict[str, Any] | None = None
    paid_at: datetime | None = None
    issued_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
