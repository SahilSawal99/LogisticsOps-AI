"""
`APP_MODE`, and what each of its three values forbids.

`DEBUG` gated these refusals before LOG-002 and still does. The reason for a
second, separate flag is in `config.py`: a boolean cannot express "a shared
test deployment, where demo auth is fine but wildcard CORS is not", and it
says nothing at all about whether *stub order data* may answer a customer.

The tests below are mostly about refusals, so each one states the single
thing it is proving. A refusal that fires for the wrong reason is as bad as
one that does not fire.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings


def settings(**kw) -> Settings:
    """
    Settings from arguments alone.

    `_env_file=None` only silences the `.env` file; `BaseSettings` still reads
    real environment variables, and `conftest.py` sets `API_KEYS` for the whole
    session. So anything a test means to be empty has to be passed as empty
    here — leaving it out reads the suite's own value and proves nothing.
    """
    # Production unless the test says otherwise: these tests are about what
    # production forbids, and the suite itself runs with APP_MODE=test.
    kw.setdefault("app_mode", "production")
    return Settings(_env_file=None, **kw)


# A valid entry: 64 hex characters, a name, a role. This was "deadbeef", which
# the real app would refuse at startup; validate_runtime() did not parse keys
# then, so it went unnoticed until it did.
CONFIGURED = {"api_keys": "d" * 64 + ":ops:admin", "cors_origins": "https://ops.example"}


# --- the shape of the setting ----------------------------------------- #

def test_production_is_the_default() -> None:
    """
    The safe value is the one you get by not thinking about it.

    Asserted against the declared field default rather than a constructed
    instance, so an `APP_MODE` in the environment cannot make this pass.
    """
    assert Settings.model_fields["app_mode"].default == "production"
    assert settings(app_mode="production").is_production


def test_otp_is_the_default_customer_auth() -> None:
    assert Settings.model_fields["customer_auth_mode"].default == "otp"


@pytest.mark.parametrize("raw,expected", [
    ("production", "production"), ("PRODUCTION", "production"),
    ("  demo  ", "demo"), ("Test", "test"),
])
def test_the_mode_is_read_case_and_space_insensitively(raw, expected) -> None:
    assert settings(app_mode=raw).mode == expected


@pytest.mark.parametrize("bad", ["staging", "prod", "live", ""])
def test_an_unknown_mode_is_refused_rather_than_guessed(bad) -> None:
    problems = settings(app_mode=bad, **CONFIGURED).validate_runtime()
    assert any("APP_MODE must be one of" in p for p in problems)


@pytest.mark.parametrize("bad", ["none", "password", ""])
def test_an_unknown_customer_auth_mode_is_refused(bad) -> None:
    problems = settings(customer_auth_mode=bad, **CONFIGURED).validate_runtime()
    assert any("CUSTOMER_AUTH_MODE must be one of" in p for p in problems)


# --- what production forbids ------------------------------------------- #

def test_a_configured_production_deployment_starts() -> None:
    assert settings(**CONFIGURED).validate_runtime() == []


def test_production_refuses_demo_customer_auth() -> None:
    """
    The one that matters most. Demo auth takes a declared email as proof of
    identity, so in production it would hand any order to anyone who names it.
    """
    problems = settings(customer_auth_mode="demo", **CONFIGURED).validate_runtime()
    assert len(problems) == 1
    assert "CUSTOMER_AUTH_MODE=demo with APP_MODE=production" in problems[0]


def test_production_refuses_wildcard_cors() -> None:
    problems = settings(
        api_keys=CONFIGURED["api_keys"], cors_origins="*"
    ).validate_runtime()
    assert any("CORS_ORIGINS is '*'" in p for p in problems)


def test_production_refuses_an_empty_api_keys() -> None:
    problems = settings(
        api_keys="", cors_origins="https://ops.example"
    ).validate_runtime()
    assert any("API_KEYS and OPERATOR_KEY are both empty" in p for p in problems)


def test_debug_cannot_unlock_what_production_forbids() -> None:
    """
    The two flags are checked independently and on purpose. If `DEBUG=true`
    relaxed `APP_MODE=production`, the second flag would be decorative.
    """
    problems = settings(
        debug=True, customer_auth_mode="demo", **CONFIGURED
    ).validate_runtime()
    assert problems, "DEBUG=true must not excuse demo auth in production"


def test_every_problem_is_reported_at_once() -> None:
    """One restart should teach you everything that is wrong, not one thing."""
    problems = settings(
        app_mode="production", customer_auth_mode="demo",
        api_keys="", cors_origins="*",
    ).validate_runtime()
    assert len(problems) == 3


def test_no_refusal_quotes_a_secret() -> None:
    """
    A startup error is read in logs and pasted into tickets. It names the
    variable to set, never the value it currently holds.
    """
    secret = "s3cr3t-key-material-do-not-print"
    problems = settings(
        app_mode="bogus", customer_auth_mode="bogus",
        api_keys=f"abc:{secret}:admin", cors_origins="*",
    ).validate_runtime()
    assert problems
    for problem in problems:
        assert secret not in problem


# --- what the other two modes allow ------------------------------------ #

@pytest.mark.parametrize("mode", ["demo", "test"])
def test_demo_and_test_allow_an_open_deployment(mode) -> None:
    """Neither is production, so neither carries production's obligations."""
    assert settings(app_mode=mode, api_keys="", cors_origins="*").validate_runtime() == []


@pytest.mark.parametrize("mode", ["demo", "test"])
def test_demo_and_test_allow_demo_customer_auth(mode) -> None:
    assert settings(app_mode=mode, customer_auth_mode="demo").validate_runtime() == []


def test_only_production_refuses_stub_data() -> None:
    assert settings(app_mode="demo").demo_data_allowed
    assert settings(app_mode="test").demo_data_allowed
    assert not settings(app_mode="production").demo_data_allowed


# --- the refusal actually stops the app -------------------------------- #

def test_the_app_refuses_to_boot_in_a_forbidden_configuration(monkeypatch) -> None:
    """
    Validation that is never called is not validation. This drives the real
    lifespan, the way a deployment would.
    """
    from app import db

    monkeypatch.setenv("APP_MODE", "production")
    monkeypatch.setenv("CUSTOMER_AUTH_MODE", "demo")
    monkeypatch.setenv("DEBUG", "true")
    get_settings.cache_clear()
    db.reset_for_tests()
    import app.main as main

    with pytest.raises(RuntimeError) as caught:
        with TestClient(main.app):
            pass

    assert "CUSTOMER_AUTH_MODE=demo" in str(caught.value)

    db.reset_for_tests()
    get_settings.cache_clear()


# --- a platform-generated operator key ---------------------------------- #
#
# The first Render deploy refused to start because API_KEYS was empty, and the
# dashboard field proved hard to set. render.yaml now has Render generate
# OPERATOR_KEY, so the service starts authenticated with nothing typed in.

GENERATED = "Zq3v9Kp1Lr7Xw2Bn5Tc8Hy4Md6Fs0Ja1Ue3Gi5Ok7Pl9"  # shape of a generated value


def test_a_generated_operator_key_alone_satisfies_production() -> None:
    s = settings(api_keys="", operator_key=GENERATED, cors_origins="")
    assert s.auth_configured
    assert s.validate_runtime() == []


def test_the_operator_key_becomes_an_admin_principal_by_its_digest() -> None:
    from app.auth import Role, hash_key

    principals = settings(api_keys="", operator_key=GENERATED).api_key_principals
    assert list(principals) == [hash_key(GENERATED)]
    assert principals[hash_key(GENERATED)].role == Role.ADMIN
    assert principals[hash_key(GENERATED)].name == "platform.operator"


def test_the_secret_itself_is_never_a_principal_key() -> None:
    """Stored by digest, like every other key -- never the raw value."""
    principals = settings(api_keys="", operator_key=GENERATED).api_key_principals
    assert GENERATED not in principals


def test_operator_key_and_api_keys_combine() -> None:
    digest = "a" * 64
    principals = settings(
        api_keys=f"{digest}:dana.reed:approver", operator_key=GENERATED
    ).api_key_principals
    assert len(principals) == 2


@pytest.mark.parametrize("weak", ["password123", "Alanwalker", "x" * 31])
def test_a_short_operator_key_is_refused(weak) -> None:
    """A typed password is not a generated secret."""
    problems = settings(api_keys="", operator_key=weak, cors_origins="").validate_runtime()
    assert any("OPERATOR_KEY is shorter than 32" in p for p in problems)


def test_the_refusal_never_quotes_the_operator_key() -> None:
    short = "short-but-secret-value"
    for p in settings(api_keys="", operator_key=short).validate_runtime():
        assert short not in p


def test_render_yaml_generates_the_operator_key() -> None:
    """The deploy fix only works if the blueprint actually asks for it."""
    from pathlib import Path

    import yaml

    blueprint = yaml.safe_load(
        (Path(__file__).resolve().parents[2] / "render.yaml").read_text()
    )
    env = {e["key"]: e for e in blueprint["services"][0]["envVars"]}
    assert env["OPERATOR_KEY"].get("generateValue") is True
    assert "value" not in env["OPERATOR_KEY"], "the secret must not be in the repo"


def test_the_app_boots_in_production_with_only_a_generated_key(monkeypatch) -> None:
    """Drive the real lifespan, as Render's deploy would."""
    from app import db

    monkeypatch.setenv("APP_MODE", "production")
    monkeypatch.setenv("CUSTOMER_AUTH_MODE", "otp")
    monkeypatch.setenv("API_KEYS", "")
    monkeypatch.setenv("OPERATOR_KEY", GENERATED)
    monkeypatch.setenv("DEBUG", "false")
    monkeypatch.setenv("CORS_ORIGINS", "")
    get_settings.cache_clear()
    db.reset_for_tests()
    import app.main as main

    with TestClient(main.app) as client:
        assert client.get("/api/health/ready").status_code == 200
        # The generated key opens the operator API; no key does not.
        assert client.get("/api/tickets?limit=1").status_code == 401
        assert client.get(
            "/api/tickets?limit=1", headers={"X-API-Key": GENERATED}
        ).status_code == 200

    db.reset_for_tests()
    get_settings.cache_clear()


# --- an API_KEYS value that parses to no keys -------------------------- #
#
# Found in code review: the startup check asked whether API_KEYS was a
# non-empty *string*, while the request check handed out anonymous admin
# whenever it parsed to no *keys*. These values sat in the gap, so production
# started, and then every caller was admin.

EMPTY_PARSING = ["API_KEYS=", '""', "''", ",", " , , ", "API_KEYS=\"\""]


@pytest.mark.parametrize("raw", EMPTY_PARSING)
def test_an_empty_parsing_key_list_does_not_count_as_configured(raw) -> None:
    s = settings(api_keys=raw, operator_key="")
    assert s.api_key_principals == {}
    assert s.auth_configured is False


@pytest.mark.parametrize("raw", EMPTY_PARSING)
def test_production_refuses_an_empty_parsing_key_list(raw) -> None:
    problems = settings(
        api_keys=raw, operator_key="", cors_origins="https://ops.example"
    ).validate_runtime()
    assert any("API_KEYS and OPERATOR_KEY are both empty" in p for p in problems)


def test_a_malformed_entry_is_a_collected_problem_not_a_traceback() -> None:
    secret = "lta_this-is-the-secret-pasted-where-the-digest-goes"
    problems = settings(
        api_keys=f"{secret}:dana:admin", operator_key="", cors_origins="https://ops.example"
    ).validate_runtime()
    assert any("API_KEYS has a malformed entry" in p for p in problems)
    for p in problems:
        assert secret not in p


@pytest.mark.parametrize("raw", ["API_KEYS=", ","])
def test_requests_fail_closed_if_an_empty_key_list_reaches_production(raw, monkeypatch) -> None:
    """
    The second layer, on its own. Startup validation is bypassed here on
    purpose -- the point is that the request check must not hand out admin
    even if a bad configuration gets past startup by some future route.
    """
    import asyncio

    from fastapi import HTTPException

    from app.auth import current_principal

    s = settings(app_mode="production", api_keys=raw, operator_key="", debug=False)
    with pytest.raises(HTTPException) as caught:
        asyncio.run(current_principal(None, None, s))
    assert caught.value.status_code == 503


def test_debug_does_not_open_production_at_request_time() -> None:
    import asyncio

    from fastapi import HTTPException

    from app.auth import current_principal

    s = settings(app_mode="production", api_keys="", operator_key="", debug=True)
    with pytest.raises(HTTPException):
        asyncio.run(current_principal(None, None, s))


def test_development_with_no_keys_is_still_open() -> None:
    """The convenience this layer keeps, so local runs are unchanged."""
    import asyncio

    from app.auth import ANONYMOUS, current_principal

    s = settings(app_mode="test", api_keys="", operator_key="", debug=True)
    assert asyncio.run(current_principal(None, None, s)) is ANONYMOUS


def test_the_app_refuses_to_boot_with_an_empty_parsing_key_list(monkeypatch) -> None:
    """Drive the real lifespan with exactly the value that used to slip through."""
    from app import db

    monkeypatch.setenv("APP_MODE", "production")
    monkeypatch.setenv("API_KEYS", "API_KEYS=")
    monkeypatch.setenv("OPERATOR_KEY", "")
    monkeypatch.setenv("DEBUG", "false")
    monkeypatch.setenv("CORS_ORIGINS", "https://ops.example")
    get_settings.cache_clear()
    db.reset_for_tests()
    import app.main as main

    with pytest.raises(RuntimeError, match="API_KEYS and OPERATOR_KEY are both empty"):
        with TestClient(main.app):
            pass

    db.reset_for_tests()
    get_settings.cache_clear()
