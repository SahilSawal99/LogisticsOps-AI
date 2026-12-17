"""
Test-wide fixtures.

The job of this file is to keep the suite hermetic. Without it, `Settings`
reads `backend/.env`, finds a real `OPENROUTER_API_KEY`, and the tests call a
paid API: they become slow, non-deterministic, dependent on someone's credit
balance, and they fail in CI where no key exists. They were doing exactly that
-- a full run made a live provider call for every ticket the rules declined to
classify, and `test_the_app_starts_and_loads_the_export` failed because the
account had run out of credit mid-suite.

So the key is cleared for every test. Code paths that need the model are tested
against a fake client instead, which is also the only way to test a timeout, a
429 or a malformed response on purpose.

A test that genuinely wants the network must ask for it explicitly with the
`live_llm` fixture and is skipped unless LIVE_LLM_TESTS=1.
"""

from __future__ import annotations

import os
import tempfile

import pytest

from app.auth import hash_key
from app.config import get_settings

# Keys the whole suite runs with. Configuring real ones -- rather than setting
# DEBUG=true to switch authentication off -- means every API test exercises the
# posture the service actually ships in, and a route that forgets its role
# dependency fails a test instead of quietly serving customer data.
TEST_VIEWER_KEY = "lta_suite_viewer_000000000000000000000"
TEST_APPROVER_KEY = "lta_suite_approver_0000000000000000000"
TEST_ADMIN_KEY = "lta_suite_admin_00000000000000000000000"

TEST_API_KEYS = ",".join([
    f"{hash_key(TEST_VIEWER_KEY)}:suite.viewer:viewer",
    f"{hash_key(TEST_APPROVER_KEY)}:suite.approver:approver",
    f"{hash_key(TEST_ADMIN_KEY)}:suite.admin:admin",
])


# At import, not in a fixture. pytest imports this file before it collects any
# test module, and test modules import `app.main`, which builds the agent --
# and its LLM client -- at import time. A fixture runs too late: the client has
# already read the real key from backend/.env, and clearing the environment
# afterwards does not take it back. That is how a run made real calls to
# OpenRouter as soon as a chat test sent a message the rules could not place.
# An environment variable beats the .env file in pydantic-settings, so these
# win from the first Settings ever built.
os.environ["OPENROUTER_API_KEY"] = ""
os.environ["LLM_DRAFTING_ENABLED"] = "false"
# The suite sends far more than 60 chat messages a minute. Rate limits are
# off for it, and tests/test_ratelimit.py switches them on deliberately.
os.environ["CHAT_RATE_GLOBAL_PER_MINUTE"] = "0"
os.environ["CHAT_RATE_GLOBAL_PER_DAY"] = "0"
os.environ["CHAT_RATE_PER_CLIENT_PER_MINUTE"] = "0"
# The suite exercises the stub order system on purpose, and production refuses
# stub data. Set here for the same reason as the key: the app reads its
# settings at import. Tests about production set APP_MODE themselves.
os.environ.setdefault("APP_MODE", "test")


@pytest.fixture(autouse=True, scope="session")
def _no_network_by_default() -> None:
    """
    Clear the API key for the whole session, before any Settings is built.

    Session-scoped and autouse: `get_settings` is lru_cached and the FastAPI app
    is constructed at import time, so this has to win the race against both.
    """
    os.environ["OPENROUTER_API_KEY"] = ""
    os.environ["LLM_DRAFTING_ENABLED"] = "false"
    os.environ.setdefault("API_KEYS", TEST_API_KEYS)
    os.environ.setdefault("DEBUG", "false")

    # A throwaway SQLite file per run. Never the developer's own database:
    # the suite seeds, decides and deletes, and doing that to real approval
    # records would be unrecoverable.
    #
    # Set DATABASE_URL yourself to run the suite against PostgreSQL instead --
    # that is how the Postgres path is verified, and the schema is identical.
    # NOTE the deliberate override rather than setdefault. The suite seeds,
    # decides and deletes; pointing it at whatever DATABASE_URL happens to be
    # exported would do that to the developer's own approval records, and
    # approvals are the one thing here that cannot be regenerated.
    #
    # To exercise the PostgreSQL path, set TEST_DATABASE_URL to a database you
    # are willing to lose:
    #   TEST_DATABASE_URL=postgresql+asyncpg://triage:...@localhost:55432/triage_test
    db_dir = tempfile.mkdtemp(prefix="lta-test-db-")
    os.environ["DATABASE_URL"] = os.environ.get(
        "TEST_DATABASE_URL",
        f"sqlite+aiosqlite:///{os.path.join(db_dir, 'triage.db')}",
    )

    get_settings.cache_clear()

    # `app.main` binds its AuditLog at import time, and pytest imports the test
    # modules -- and therefore the app -- during collection, before this fixture
    # runs. Setting the environment variable alone is not enough: the already
    # constructed logger has to be replaced too.
    from app import db

    # The engine is built lazily, but anything that already grabbed one must
    # let go of it so the test database is the one actually used. The audit
    # trail now lives in that database too, so isolating it needs nothing
    # further.
    db.reset_for_tests()

    # A long-lived test database has to start every run with the schema the
    # models describe, not whatever an earlier run left behind.
    #
    # `create_all` creates missing tables and never alters an existing one.
    # Against a `TEST_DATABASE_URL` that predates a column change, the suite
    # failed 35 tests in a row on the first run and then passed on every run
    # after -- because `test_store.py` and `test_observability.py` happen to
    # call `drop_all` partway through, rebuilding the table fresh for whoever
    # ran next. A failure that heals itself on retry is the worst kind to
    # have in a suite, so the schema is rebuilt here, once, before anything.
    #
    # Safe because of the rule above: this database is one the developer
    # has declared they are willing to lose. A fresh SQLite file needs none of
    # it, and CI's PostgreSQL starts empty, so neither ever saw the problem.
    if "TEST_DATABASE_URL" in os.environ:
        import asyncio

        from app.db_models import Base

        async def _rebuild() -> None:
            engine = db.get_engine()
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.drop_all)
                await connection.run_sync(Base.metadata.create_all)
            await engine.dispose()

        asyncio.run(_rebuild())
        db.reset_for_tests()

    yield
    get_settings.cache_clear()


@pytest.fixture(scope="session")
def admin_headers() -> dict[str, str]:
    """
    Credentials for a test that does not care about authorisation.

    Session-scoped so a module-scoped client fixture can depend on it.
    """
    return {"X-API-Key": TEST_ADMIN_KEY}


@pytest.fixture(scope="module")
def client(admin_headers):
    """
    An authenticated client against the real app, shared by the modules that
    exercise endpoints rather than authorisation.

    The engine is reset either side. Each TestClient runs the app on a new
    event loop, and an asyncpg connection belongs to the loop that opened it,
    so a pooled connection carried over from another module's client raises
    "attached to a different loop". Production has one loop for the process's
    life; this is a property of the harness, but it has to be handled or the
    PostgreSQL run fails where the SQLite run passes.
    """
    from fastapi.testclient import TestClient

    from app import db
    from app.main import app

    db.reset_for_tests()
    with TestClient(app, headers=admin_headers) as test_client:
        yield test_client
    db.reset_for_tests()


@pytest.fixture(scope="session")
def approver_headers() -> dict[str, str]:
    return {"X-API-Key": TEST_APPROVER_KEY}


@pytest.fixture(scope="session")
def viewer_headers() -> dict[str, str]:
    return {"X-API-Key": TEST_VIEWER_KEY}


@pytest.fixture
def settings():
    """The settings the tests run against: no key, so no network."""
    return get_settings()


@pytest.fixture
def live_llm():
    """
    Opt in to real provider calls: `LIVE_LLM_TESTS=1 pytest -m live`.

    Costs money and needs credit on the account, so it is never part of a
    default run.
    """
    if os.environ.get("LIVE_LLM_TESTS") != "1":
        pytest.skip("live LLM tests are off; set LIVE_LLM_TESTS=1 to run them")
    key = os.environ.get("REAL_OPENROUTER_API_KEY", "")
    if not key:
        pytest.skip("REAL_OPENROUTER_API_KEY is not set")
    os.environ["OPENROUTER_API_KEY"] = key
    get_settings.cache_clear()
    yield get_settings()
    os.environ["OPENROUTER_API_KEY"] = ""
    get_settings.cache_clear()
