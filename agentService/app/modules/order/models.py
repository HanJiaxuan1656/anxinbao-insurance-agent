from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, JSON, Numeric, String, Uuid
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.common.models import Base, CreateAtMixin, UpdateAtMixin

_JSONType = JSON().with_variant(JSONB(), "postgresql")
_UUIDArrayType = JSON().with_variant(ARRAY(PG_UUID(as_uuid=True)), "postgresql")


class Order(Base, CreateAtMixin, UpdateAtMixin):
    """用户投保订单"""

    __tablename__ = "orders"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[int] = mapped_column(BigInteger, nullable=False, index=True)
    thread_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    order_number: Mapped[str] = mapped_column(String(40), nullable=False, unique=True)
    confirmation_id: Mapped[str | None] = mapped_column(String(60), unique=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(160), unique=True)
    idempotency_fingerprint: Mapped[str | None] = mapped_column(String(64))
    items: Mapped[list[dict[str, Any]]] = mapped_column(_JSONType, nullable=False, default=list)
    quote_ids: Mapped[list[UUID]] = mapped_column(_UUIDArrayType, nullable=False, default=list)
    total_premium: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    recommendation_snapshot: Mapped[dict[str, Any] | None] = mapped_column(_JSONType)
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="pending_payment", server_default="pending_payment"
    )
