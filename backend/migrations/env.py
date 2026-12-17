"""
Alembic environment.

Reads the URL from the application's own settings rather than alembic.ini, so
a migration always runs against the database the app would use and no
credential is ever written into a committed file.

Async, because the application's engine is. Alembic's migration step itself is
synchronous, so the async connection is handed to it through `run_sync`.
"""

from __future__ import annotations

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy.ext.asyncio import create_async_engine

from app.config import get_settings
from app.db_models import Base

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# What `--autogenerate` compares the database against.
target_metadata = Base.metadata


def _url() -> str:
    return get_settings().database_url


def run_migrations_offline() -> None:
    """Emit SQL to stdout instead of running it, for review or a DBA."""
    context.configure(
        url=_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def _run(connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        # Catches a column whose type changed, which is the kind of drift that
        # otherwise only shows up as a runtime error in production.
        compare_type=True,
        # SQLite cannot ALTER most things in place; batch mode rewrites the
        # table instead, so the same migration runs on both backends.
        render_as_batch=_url().startswith("sqlite"),
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = create_async_engine(_url(), future=True)
    async with engine.connect() as connection:
        await connection.run_sync(_run)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
