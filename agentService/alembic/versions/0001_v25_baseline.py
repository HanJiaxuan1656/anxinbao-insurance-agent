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
    if not sa.inspect(op.get_bind()).has_table("products"):
        raise RuntimeError("Initialize deploy/postgres/init/01–03 before stamping head")


def downgrade() -> None:
    pass
