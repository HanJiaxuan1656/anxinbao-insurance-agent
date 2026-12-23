from datetime import datetime, timezone
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    Uuid,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.common.models import Base
import app.modules.auth.models  # noqa: F401
import app.modules.policy.models  # noqa: F401
import app.modules.product.models  # noqa: F401


class Claim(Base):
    """用户理赔记录"""

    __tablename__ = "claims"
    __table_args__ = (
        Index(
            "uk_claims_user_request", "user_id", "client_request_id", unique=True,
            postgresql_where=text("client_request_id IS NOT NULL"),
            sqlite_where=text("client_request_id IS NOT NULL"),
        ),
        Index(
            "uk_claims_claim_number",
            "claim_number",
            unique=True,
            postgresql_where=text("claim_number IS NOT NULL"),
            sqlite_where=text("claim_number IS NOT NULL"),
        ),
        Index(
            "uk_claims_thread_draft",
            "thread_id",
            "draft_id",
            unique=True,
            sqlite_where=text("thread_id IS NOT NULL AND draft_id IS NOT NULL"),
            postgresql_where=text("thread_id IS NOT NULL AND draft_id IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False, index=True)
    client_request_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    request_fingerprint: Mapped[str | None] = mapped_column(String(64))
    thread_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    draft_id: Mapped[UUID | None] = mapped_column(Uuid(as_uuid=True))
    policy_id: Mapped[UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey("policies.id")
    )
    product_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("products.id")
    )
    claim_number: Mapped[str | None] = mapped_column(String(60))
    claim_type: Mapped[str] = mapped_column(String(50), nullable=False)
    requested_amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    approved_amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    legacy_amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2))
    incident_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="submitted", server_default="submitted"
    )
    review_note: Mapped[str | None] = mapped_column(Text)
    submitted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
    )
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    @property
    def amount(self) -> Decimal | None:
        """旧版只读展示字段，不能用作审核或赔付依据。"""
        return self.approved_amount if self.status in ("approved", "paid") else self.requested_amount
