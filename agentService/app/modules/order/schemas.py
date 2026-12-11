from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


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
