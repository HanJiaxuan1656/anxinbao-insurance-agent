from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    Column,
    ForeignKey,
    Index,
    MetaData,
    String,
    Table,
    Text,
    Uuid,
    UniqueConstraint,
    desc,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.common.models import Base, CreateAtMixin, UpdateAtMixin

# The business service owns this table; keeping its FK target outside Base.metadata
# prevents application metadata from attempting to create a partial users table.
_external_tables = MetaData()
_users_table = Table(
    "users",
    _external_tables,
    Column("id", BigInteger, primary_key=True),
)


class HumanHandoffTicket(Base, CreateAtMixin, UpdateAtMixin):
    """A support ticket created after a user approves a handoff draft."""

    __tablename__ = "human_handoff_tickets"
    __table_args__ = (
        UniqueConstraint(
            "thread_id",
            "draft_id",
            name="uk_human_handoff_tickets_thread_draft",
        ),
        CheckConstraint(
            "status IN ('open', 'in_progress', 'resolved', 'closed', 'withdrawn', 'pending_representative')",
            name="chk_human_handoff_tickets_status",
        ),
        Index(
            "idx_human_handoff_tickets_user_created",
            "user_id",
            desc("created_at"),
        ),
        Index("idx_human_handoff_tickets_thread", "thread_id"),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    user_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey(_users_table.c.id), nullable=False
    )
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


class HumanHandoffTicketEvent(Base, CreateAtMixin):
    """An immutable operator contact outcome or follow-up record."""

    __tablename__ = "human_handoff_ticket_events"
    __table_args__ = (
        CheckConstraint(
            "outcome IN ('contact_no_answer', 'follow_up_needed', 'user_withdrew', "
            "'issue_resolved', 'representative_requested')",
            name="chk_human_handoff_ticket_events_outcome",
        ),
        Index(
            "idx_human_handoff_ticket_events_ticket_created",
            "ticket_id",
            "created_at",
            "id",
        ),
    )

    id: Mapped[UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid4)
    ticket_id: Mapped[UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("human_handoff_tickets.id", ondelete="CASCADE"),
        nullable=False,
    )
    outcome: Mapped[str] = mapped_column(String(40), nullable=False)
    note: Mapped[str | None] = mapped_column(Text)
    follow_up_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
