"""V25 baseline schema snapshot.

Revision ID: 0001_v25_baseline
Revises:
Create Date: 2026-12-17
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0001_v25_baseline"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """确保基线核心表在脱离 initdb.d 的空库场景下也能创建（已有表自动跳过）。"""
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if inspector.has_table("products"):
        return

    from app.common.models import Base
    import app.modules.auth.models  # noqa: F401
    import app.modules.chat_thread.models  # noqa: F401
    import app.modules.claim.models  # noqa: F401
    import app.modules.human_ticket.models  # noqa: F401
    import app.modules.insurance_plan.models  # noqa: F401
    import app.modules.order.models  # noqa: F401
    import app.modules.policy.models  # noqa: F401
    import app.modules.pricing.models  # noqa: F401
    import app.modules.product.models  # noqa: F401
    import app.rag.models  # noqa: F401

    # 基线快照仅创建 V25 之前的既有业务表，留出 V26 新增结构由 0002 执行。
    tables = [
        t
        for name, t in Base.metadata.tables.items()
        if name != "agent_audit_logs"
    ]
    Base.metadata.create_all(bind=bind, tables=tables, checkfirst=True)


def downgrade() -> None:
    pass
