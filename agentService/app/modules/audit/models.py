"""工作台操作审计日志模型。"""

from datetime import datetime, timezone
import secrets
import threading
import time
from typing import Any
from uuid import UUID

from sqlalchemy import BigInteger, DateTime, ForeignKey, JSON, String, Text, Uuid, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.common.models import Base
import app.modules.auth.models  # noqa: F401

_JSONType = JSON().with_variant(JSONB(), "postgresql")
_AUDIT_ID_LOCK = threading.Lock()
_LAST_AUDIT_MS = 0
_LAST_AUDIT_SEQ = 0


def generate_monotonic_audit_id() -> UUID:
    """生成带毫秒级单调序的 UUIDv7，避免同时间戳审计记录排序不确定。"""
    global _LAST_AUDIT_MS, _LAST_AUDIT_SEQ
    now_ms = time.time_ns() // 1_000_000
    with _AUDIT_ID_LOCK:
        if now_ms > _LAST_AUDIT_MS:
            _LAST_AUDIT_MS = now_ms
            _LAST_AUDIT_SEQ = 0
        else:
            _LAST_AUDIT_SEQ += 1
            if _LAST_AUDIT_SEQ >= 0x1000:
                _LAST_AUDIT_MS += 1
                _LAST_AUDIT_SEQ = 0
        ts_ms = _LAST_AUDIT_MS
        seq = _LAST_AUDIT_SEQ

    raw = (
        ((ts_ms & 0xFFFFFFFFFFFF) << 80)
        | (0x7 << 76)
        | ((seq & 0xFFF) << 64)
        | (0x2 << 62)
        | secrets.randbits(62)
    )
    return UUID(int=raw)


class AgentAuditLog(Base):
    """客服工单与理赔审核工作台操作审计流水。"""

    __tablename__ = "agent_audit_logs"

    id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=generate_monotonic_audit_id
    )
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
