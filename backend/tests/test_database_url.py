"""
Database URLs as hosting providers hand them out.

Render's connection string is `postgresql://...`. Given exactly that, the
service used to crash at boot with `ModuleNotFoundError: No module named
'psycopg'` -- SQLAlchemy reads a bare `postgresql://` as "use the sync psycopg
driver", which this app does not install. DEPLOYMENT.md asked for a manual
edit to work around it, and a manual step missed on a first deploy is a crash
loop. These pin the rewrite that replaced the manual step.
"""

from __future__ import annotations

import pytest

from app.config import Settings


def url(raw: str) -> str:
    return Settings(_env_file=None, database_url=raw).database_url


@pytest.mark.parametrize("raw,expected", [
    # Render, Railway, Fly
    ("postgresql://u:p@host/db", "postgresql+asyncpg://u:p@host/db"),
    # Heroku's older spelling
    ("postgres://u:p@host:5432/db", "postgresql+asyncpg://u:p@host:5432/db"),
])
def test_a_provider_url_gets_the_async_driver(raw, expected):
    assert url(raw) == expected


@pytest.mark.parametrize("raw", [
    "postgresql+asyncpg://u:p@host/db",
    "postgresql+psycopg://u:p@host/db",
    "sqlite+aiosqlite:///data/triage.db",
])
def test_a_url_that_names_its_driver_is_left_exactly_alone(raw):
    """An explicit driver is the operator's choice, even one that will fail."""
    assert url(raw) == raw


@pytest.mark.parametrize("mode", ["require", "verify-full", "disable"])
def test_sslmode_is_translated_not_dropped(mode):
    """
    asyncpg rejects libpq's `sslmode`. Dropping it would quietly turn a
    required TLS connection into an optional one, so it is renamed.
    """
    assert url(f"postgresql://u:p@host/db?sslmode={mode}") == (
        f"postgresql+asyncpg://u:p@host/db?ssl={mode}"
    )


def test_other_query_parameters_survive_in_order():
    assert url("postgresql://u:p@host/db?application_name=api&sslmode=require&x=1") == (
        "postgresql+asyncpg://u:p@host/db?application_name=api&ssl=require&x=1"
    )


def test_a_password_containing_the_scheme_text_is_not_rewritten():
    """Only the leading scheme is touched; the rest of the URL is opaque."""
    assert url("postgresql://u:postgres://x@host/db") == (
        "postgresql+asyncpg://u:postgres://x@host/db"
    )
