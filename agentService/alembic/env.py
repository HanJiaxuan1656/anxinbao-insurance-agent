from __future__ import annotations

from logging.config import fileConfig
import os

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.common.models import Base
from app.core.config import settings

# 确保所有 ORM 模型被导入并注册到 Base.metadata
import app.modules.audit.models  # noqa: F401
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

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def _sync_database_url() -> str:
    override = os.getenv("ALEMBIC_DATABASE_URL", "").strip()
    if override:
        return override
    return settings.db.build_url("postgresql+psycopg")


def run_migrations_offline() -> None:
    url = _sync_database_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    section = config.get_section(config.config_ini_section, {})
    section["sqlalchemy.url"] = _sync_database_url()
    connectable = engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
