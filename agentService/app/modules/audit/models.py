"""工作台操作审计日志模型。"""

from datetime import datetime, timezone
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, DateTime, ForeignKey, JSON, String, Text, Uuid, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.common.models import Base
import app.modules.auth.models  # noqa: F401

_JSONType = JSON().with_variant(JSONB(), "postgresql")


class AgentAuditLog(Base):
    """客服工单与理赔审核工作台操作审计流水。"""

    __tablename__ = "agent_audit_logs"

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    entity_type: Mapped[str] = mapped_column(String(30), nullable=False)
    entity_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    action: Mapped[str] = mapped_column(String(50), nullable=False)
    operator_type: Mapped[str] = mapped_column(String(30), nullable=False)
    operator_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("users.id", ondelete="SET NULL")
    )
    operator_name: Mapped[str] = mapped_column(String(120), nullable=False)
    before_state: Mapped[dict[str, Any]] = mapped_column(_JSONType, nullable=False, default=dict)
    after_state: Mapped[dict[str, Any]] = mapped_column(_JSONType, nullable=False, default=dict)
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        server_default=func.now(),
        nullable=False,
    )
