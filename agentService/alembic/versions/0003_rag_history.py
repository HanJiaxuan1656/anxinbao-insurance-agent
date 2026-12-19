"""Keep the last published manifest for operational rollback."""
from alembic import op

revision = "0003_rag_history"
down_revision = "0002_v26_rules_rbac_audit"


def upgrade():
    op.execute("ALTER TABLE rag_ingestion_manifest ADD COLUMN IF NOT EXISTS previous_manifest JSONB;")


def downgrade():
    op.execute("ALTER TABLE rag_ingestion_manifest DROP COLUMN IF EXISTS previous_manifest")
