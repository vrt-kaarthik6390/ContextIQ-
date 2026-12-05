"""Alembic async migration environment for ContextIQ."""

import asyncio
from logging.config import fileConfig

from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from alembic import context
from app.agents import models as _agents_models  # noqa: F401
from app.context_graph import models as _context_graph_models  # noqa: F401
from app.core.config import get_settings
from app.database.connection import models as _connection_models  # noqa: F401
from app.db.base import Base
from app.governance import models as _governance_models  # noqa: F401
from app.governance import provenance as _provenance_models  # noqa: F401
from app.mcp import models as _mcp_models  # noqa: F401
from app.metadata.providers import models as _metadata_provider_models  # noqa: F401
from app.metadata.registry import models as _metadata_registry_models  # noqa: F401
from app.observability import audit as _audit_models  # noqa: F401
from app.rag import models as _rag_models  # noqa: F401
from app.security import models as _security_models  # noqa: F401

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

config.set_main_option("sqlalchemy.url", get_settings().DATABASE_URL)
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode."""
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    """Run migrations against an active synchronous connection."""
    context.configure(connection=connection, target_metadata=target_metadata)

    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    """Create an async engine and run migrations."""
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
