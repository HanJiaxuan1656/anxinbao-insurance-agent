from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import BigInteger, DateTime, ForeignKey, String, Text, Uuid, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.common.models import Base, CreateAtMixin, UpdateAtMixin
import app.modules.auth.models  # noqa: F401


class HumanHandoffTicket(Base, CreateAtMixin, UpdateAtMixin):
    """A support ticket created after a user approves a handoff draft."""

    __tablename__ = "human_handoff_tickets"
    __table_args__ = (
        UniqueConstraint(
            "thread_id",
            "draft_id",
            name="uk_human_handoff_tickets_thread_draft",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False, index=True)
    thread_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    draft_id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    category: Mapped[str] = mapped_column(String(50), nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    contact_name: Mapped[str | None] = mapped_column(String(100))
    contact_phone: Mapped[str | None] = mapped_column(String(40))
    policy_no: Mapped[str | None] = mapped_column(String(80))
    preferred_time: Mapped[str | None] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(
        String(30), nullable=False, default="open", server_default="open"
    )
    handler_note: Mapped[str | None] = mapped_column(Text)
    handled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    def __repr__(self) -> str:
        """Avoid putting raw contact or policy values into application logs."""
        return (
            "HumanHandoffTicket("
            f"id={self.id!r}, user_id={self.user_id!r}, "
            f"thread_id={self.thread_id!r}, draft_id={self.draft_id!r}, "
            f"category={self.category!r}, status={self.status!r}, "
            "contact_phone='[MASKED]', policy_no='[MASKED]'"
            ")"
        )
