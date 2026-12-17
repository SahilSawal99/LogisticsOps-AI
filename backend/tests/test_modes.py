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
    return Settings(_env_file=None, **kw)


CONFIGURED = {"api_keys": "deadbeef:ops:admin", "cors_origins": "https://ops.example"}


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
    assert any("API_KEYS is empty" in p for p in problems)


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
