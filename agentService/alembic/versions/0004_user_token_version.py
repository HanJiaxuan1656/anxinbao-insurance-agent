"""Add users.token_version for server-side JWT revocation."""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0004_user_token_version"
down_revision: Union[str, None] = "0003_rag_history"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS token_version INTEGER NOT NULL DEFAULT 1;"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS token_version;")
