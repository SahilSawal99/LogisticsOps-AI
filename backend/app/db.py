"""
Database engine and session lifecycle.

One engine per process, created at startup and disposed at shutdown. Sessions
are created per unit of work rather than shared, because a SQLAlchemy
`AsyncSession` is not safe to use from two tasks at once and FastAPI will
happily run two requests concurrently.

Two backends are supported on purpose:

  PostgreSQL  the deployment target. Connection pooling, real concurrency,
              JSONB, and state that survives a restart and is shared between
              workers.
  SQLite      the default, so `git clone && pip install && uvicorn` still
              works with nothing else installed, and so the test suite runs in
              milliseconds against a file in a temp directory.

The schema is written once and runs on both. Where they differ -- JSONB, the
`pool_size` arguments SQLite does not accept -- the difference is handled here
rather than leaking into the repository.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from .config import Settings, get_settings
from .db_models import Base

logger = logging.getLogger(__name__)

_engine: AsyncEngine | None = None
_sessionmaker: async_sessionmaker[AsyncSession] | None = None


def _engine_kwargs(settings: Settings) -> dict[str, Any]:
    """Pool settings that make sense for the backend actually in use."""
    url = settings.database_url
    if url.startswith("sqlite"):
        # SQLite has no server to pool connections to, and passing pool_size
        # to its pool implementation raises.
        return {}
    return {
        "pool_size": settings.db_pool_size,
        "max_overflow": settings.db_max_overflow,
        "pool_timeout": settings.db_pool_timeout_seconds,
        # Verify a connection before handing it out. Without this, a database
        # restart or an idle connection reaped by a proxy surfaces as a failed
        # request rather than a reconnect.
        "pool_pre_ping": True,
        "pool_recycle": settings.db_pool_recycle_seconds,
    }


def get_engine(settings: Settings | None = None) -> AsyncEngine:
    global _engine
    if _engine is None:
        settings = settings or get_settings()
        _engine = create_async_engine(
            settings.database_url,
            echo=settings.db_echo,
            future=True,
            **_engine_kwargs(settings),
        )
        logger.info("Database engine created for %s", redact_url(settings.database_url))
    return _engine


def get_sessionmaker(settings: Settings | None = None) -> async_sessionmaker[AsyncSession]:
    global _sessionmaker
    if _sessionmaker is None:
        _sessionmaker = async_sessionmaker(
            bind=get_engine(settings),
            expire_on_commit=False,  # objects stay readable after commit
            autoflush=False,
        )
    return _sessionmaker


async def init_models(settings: Settings | None = None) -> None:
    """
    Create any missing tables.

    **Alembic owns the schema now** -- `alembic upgrade head`, run by the
    container's entrypoint before the app starts. This stays as the path for a
    fresh local database and for the tests, where creating tables directly is
    faster and there is nothing to migrate.

    It creates missing tables and never alters an existing one. That is
    exactly how a deployed container ended up crash-looping on "column
    tickets.external_id does not exist": the models had the column, the
    database did not, and `create_all` had no opinion about the difference.
    If the database already has tables, this is a no-op and the migration is
    what actually moves it forward.
    """
    engine = get_engine(settings)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    logger.info("Database schema ready")


async def dispose_engine() -> None:
    """Close every pooled connection. Called from the lifespan's shutdown."""
    global _engine, _sessionmaker
    if _engine is not None:
        await _engine.dispose()
        logger.info("Database connections closed")
    _engine = None
    _sessionmaker = None


def reset_for_tests() -> None:
    """Drop the cached engine so the next call picks up new settings."""
    global _engine, _sessionmaker
    _engine = None
    _sessionmaker = None


def redact_url(url: str) -> str:
    """
    A database URL without its password, for logs.

    `postgresql+asyncpg://triage:hunter2@db:5432/triage`
        -> `postgresql+asyncpg://triage:***@db:5432/triage`
    """
    if "://" not in url:
        return url
    scheme, _, rest = url.partition("://")
    if "@" not in rest:
        return url
    credentials, _, host = rest.partition("@")
    user, sep, _password = credentials.partition(":")
    return f"{scheme}://{user}{sep}{'***' if sep else ''}@{host}"


async def healthcheck() -> dict[str, Any]:
    """Whether the database is actually reachable, for /api/health."""
    from sqlalchemy import text

    settings = get_settings()
    try:
        async with get_sessionmaker().begin() as session:
            await session.execute(text("SELECT 1"))
        return {
            "connected": True,
            "backend": settings.database_url.split("://", 1)[0],
            "url": redact_url(settings.database_url),
        }
    except Exception as exc:  # noqa: BLE001 - reported, never raised at a probe
        logger.error("Database healthcheck failed: %s", exc)
        return {
            "connected": False,
            "backend": settings.database_url.split("://", 1)[0],
            "url": redact_url(settings.database_url),
            "error": str(exc)[:200],
        }
