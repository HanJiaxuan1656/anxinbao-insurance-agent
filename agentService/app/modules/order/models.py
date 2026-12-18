from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, ForeignKey, JSON, Numeric, String, Uuid
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

from app.common.models import Base, CreateAtMixin, UpdateAtMixin
import app.modules.auth.models  # noqa: F401
import app.modules.insurance_plan.models  # noqa: F401
import app.modules.pricing.models  # noqa: F401

_JSONType = JSON().with_variant(JSONB(), "postgresql")


class UUIDListType(TypeDecorator):
    """在 PostgreSQL 上存为 UUID[]，在 SQLite 上存为 JSON 字符串数组，Python 层统一为 list[UUID]。"""

    impl = JSON
    cache_ok = True

    def load_dialect_impl(self, dialect):
        if dialect.name == "postgresql":
            return dialect.type_descriptor(ARRAY(PG_UUID(as_uuid=True)))
        return dialect.type_descriptor(JSON())

    def process_bind_param(self, value, dialect):
        if not value:
            return []
        if dialect.name == "postgresql":
            return [item if isinstance(item, UUID) else UUID(str(item)) for item in value]
        return [str(item) for item in value]

    def process_result_value(self, value, dialect):
        if not value:
            return []
        return [item if isinstance(item, UUID) else UUID(str(item)) for item in value]


class Order(Base, CreateAtMixin, UpdateAtMixin):
    """用户投保订单"""

    __tablename__ = "orders"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False, index=True)
    thread_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    order_number: Mapped[str] = mapped_column(String(40), nullable=False, unique=True)
    confirmation_id: Mapped[str | None] = mapped_column(String(60), unique=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(160), unique=True)
    idempotency_fingerprint: Mapped[str | None] = mapped_column(String(64))
    quote_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("premium_quotes.id"), index=True
    )
    plan_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("insurance_plans.id", ondelete="SET NULL")
    )
    plan_item_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("insurance_plan_items.id", ondelete="SET NULL")
    )
    items: Mapped[list[dict[str, Any]]] = mapped_column(_JSONType, nullable=False, default=list)
    quote_ids: Mapped[list[UUID]] = mapped_column(UUIDListType(), nullable=False, default=list)
    total_premium: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    recommendation_snapshot: Mapped[dict[str, Any] | None] = mapped_column(_JSONType)
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="pending_payment", server_default="pending_payment"
    )
