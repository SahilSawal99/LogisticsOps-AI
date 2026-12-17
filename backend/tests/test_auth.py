"""
Authentication, authorisation, and the audit trail.

These are the controls that make the difference between "a demo on localhost"
and "a service holding customer data". Before them, an unauthenticated caller
could read every complainant's name, email and complaint text, and could
approve a reply committing a refund, with the approver's name recorded as
whatever string the client chose to send.

The tests that matter most here are the negative ones: that a missing key is
refused, that a viewer cannot approve, and that the audit record says who
really acted rather than who the request claimed.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.auth import ANONYMOUS, Role, hash_key, parse_api_keys

VIEWER_KEY = "lta_test_viewer_key_000000000000000000"
APPROVER_KEY = "lta_test_approver_key_0000000000000000"
ADMIN_KEY = "lta_test_admin_key_00000000000000000000"

API_KEYS = ",".join([
    f"{hash_key(VIEWER_KEY)}:tess.viewer:viewer",
    f"{hash_key(APPROVER_KEY)}:dana.approver:approver",
    f"{hash_key(ADMIN_KEY)}:sam.admin:admin",
])


@pytest.fixture
def secured(tmp_path, monkeypatch):
    """
    An app instance with real keys configured and an isolated audit log.

    The engine is reset either side. Each `TestClient` runs the app on a new
    event loop, and an asyncpg connection belongs to the loop that opened it --
    reusing a pooled one across loops raises "attached to a different loop".
    Production has one loop for the process's life, so this is a property of
    the test harness rather than of the application, but it has to be handled
    or the Postgres run fails where the SQLite run passes.
    """
    from app import db
    from app.config import get_settings

    monkeypatch.setenv("API_KEYS", API_KEYS)
    monkeypatch.setenv("DEBUG", "false")
    get_settings.cache_clear()
    db.reset_for_tests()

    import app.main as main

    with TestClient(main.app) as client:
        yield client

    db.reset_for_tests()
    get_settings.cache_clear()


def auth(key: str) -> dict[str, str]:
    return {"X-API-Key": key}


# --------------------------------------------------------------------------- #
# Parsing configuration
# --------------------------------------------------------------------------- #

def test_keys_are_configured_as_digests_not_secrets():
    parsed = parse_api_keys(f"{hash_key('s3cret')}:dana:approver")
    principal = parsed[hash_key("s3cret")]
    assert principal.name == "dana"
    assert principal.role is Role.APPROVER
    assert "s3cret" not in str(parsed), "the secret must never be stored"


def test_pasting_the_raw_key_into_config_is_rejected_loudly():
    """
    The likeliest configuration mistake, and a silent accept would mean a key
    that never matches and an operator who cannot log in for reasons nobody
    can see.
    """
    with pytest.raises(ValueError, match="SHA-256 hex digest"):
        parse_api_keys("lta_an_actual_secret_key:dana:approver")


@pytest.mark.parametrize(
    "bad",
    [
        f"{hash_key('k')}:dana",                 # no role
        f"{hash_key('k')}:dana:wizard",          # unknown role
        f"{hash_key('k')}::approver",            # no name
    ],
)
def test_a_malformed_entry_raises_rather_than_being_skipped(bad):
    """Skipping one would mean a key that quietly stops working."""
    with pytest.raises(ValueError):
        parse_api_keys(bad)


def test_an_empty_configuration_parses_to_no_principals():
    assert parse_api_keys("") == {}
    assert parse_api_keys("  ,  ") == {}


# --------------------------------------------------------------------------- #
# Authentication
# --------------------------------------------------------------------------- #

def test_without_a_key_customer_data_is_refused(secured):
    response = secured.get("/api/tickets")
    assert response.status_code == 401
    assert "WWW-Authenticate" in response.headers


def test_an_unrecognised_key_is_refused(secured):
    assert secured.get("/api/tickets", headers=auth("lta_not_a_real_key")).status_code == 401


def test_a_valid_key_is_accepted(secured):
    assert secured.get("/api/tickets?limit=1", headers=auth(VIEWER_KEY)).status_code == 200


def test_either_header_style_works(secured):
    assert secured.get("/api/tickets?limit=1", headers=auth(VIEWER_KEY)).status_code == 200
    assert secured.get(
        "/api/tickets?limit=1",
        headers={"Authorization": f"Bearer {VIEWER_KEY}"},
    ).status_code == 200


def test_health_stays_public_so_probes_keep_working(secured):
    """A liveness probe cannot hold a credential."""
    response = secured.get("/api/health")
    assert response.status_code == 200
    assert response.json()["authenticated"] is True


def test_health_reports_an_unauthenticated_deployment_as_degraded(monkeypatch):
    """Running open is a working service, but it is not a healthy one."""
    from app.config import get_settings

    # Open is only permitted in development, so that is the shape of the test.
    # `APP_MODE=test` is what says so since LOG-002: production refuses an
    # empty API_KEYS outright, which is the next test down.
    from app import db

    monkeypatch.setenv("APP_MODE", "test")
    monkeypatch.setenv("API_KEYS", "")
    monkeypatch.setenv("DEBUG", "true")
    get_settings.cache_clear()
    db.reset_for_tests()
    import app.main as main

    with TestClient(main.app) as client:
        body = client.get("/api/health").json()
    assert body["authenticated"] is False
    assert body["status"] == "degraded"
    db.reset_for_tests()
    get_settings.cache_clear()


def test_the_app_refuses_to_start_unauthenticated_outside_development(monkeypatch):
    """
    The guard that matters. Shipping this service with API_KEYS unset should
    be impossible to do by accident, so it fails at boot rather than serving
    customer data to anyone who asks.
    """
    from app.config import get_settings

    from app import db

    monkeypatch.setenv("API_KEYS", "")
    monkeypatch.setenv("APP_MODE", "production")
    monkeypatch.setenv("DEBUG", "false")
    get_settings.cache_clear()
    db.reset_for_tests()
    import app.main as main

    with pytest.raises(RuntimeError, match="API_KEYS and OPERATOR_KEY are both empty"):
        with TestClient(main.app):
            pass
    db.reset_for_tests()
    get_settings.cache_clear()


# --------------------------------------------------------------------------- #
# Authorisation
# --------------------------------------------------------------------------- #

def test_a_viewer_cannot_approve_a_refund(secured):
    approvals = secured.get("/api/approvals?limit=1", headers=auth(VIEWER_KEY)).json()
    request_id = approvals["approvals"][0]["request_id"]

    response = secured.post(
        f"/api/approvals/{request_id}/decide",
        json={"approved": True},
        headers=auth(VIEWER_KEY),
    )
    assert response.status_code == 403
    assert "approver" in response.json()["detail"]


def test_a_viewer_cannot_upload_reference_documents(secured):
    response = secured.post(
        "/api/rag/upload",
        files={"file": ("x.csv", b"a,b\n1,2\n", "text/csv")},
        headers=auth(VIEWER_KEY),
    )
    assert response.status_code == 403


def test_an_approver_cannot_delete_documents(secured):
    response = secured.delete("/api/rag/documents/anything", headers=auth(APPROVER_KEY))
    assert response.status_code == 403


def test_an_admin_outranks_the_lower_roles(secured):
    """Roles are ordered, so admin implies viewer without being listed."""
    assert secured.get("/api/tickets?limit=1", headers=auth(ADMIN_KEY)).status_code == 200
    assert secured.get("/api/metrics", headers=auth(ADMIN_KEY)).status_code == 200


# --------------------------------------------------------------------------- #
# The audit trail
# --------------------------------------------------------------------------- #

def test_the_audit_records_who_really_approved_not_who_was_claimed(secured):
    """
    The whole point of the change. `decided_by` in the body is ignored; the
    authenticated principal is recorded instead.
    """
    approvals = secured.get("/api/approvals?limit=1", headers=auth(APPROVER_KEY)).json()
    request_id = approvals["approvals"][0]["request_id"]

    response = secured.post(
        f"/api/approvals/{request_id}/decide",
        json={"approved": True, "decided_by": "somebody.else"},
        headers=auth(APPROVER_KEY),
    )
    assert response.status_code == 200
    assert response.json()["approval"]["decided_by"] == "dana.approver"

    events = secured.get("/api/audit?limit=5", headers=auth(ADMIN_KEY)).json()["events"]
    event = events[0]
    assert event["action"] == "approval.decided"
    assert event["actor"] == "dana.approver"
    assert event["actor_role"] == "approver"
    assert event["approved"] is True
    assert "somebody.else" not in str(event)
    # The request that caused it, so the entry joins to the log lines behind it.
    assert event["request_id"]


def test_the_audit_distinguishes_approved_as_drafted_from_rewritten(secured):
    """A run of edits is the clearest signal that the drafting is wrong."""
    approvals = secured.get("/api/approvals?limit=2", headers=auth(APPROVER_KEY)).json()
    first, second = approvals["approvals"][0], approvals["approvals"][1]

    secured.post(f"/api/approvals/{first['request_id']}/decide",
                 json={"approved": True}, headers=auth(APPROVER_KEY))
    secured.post(f"/api/approvals/{second['request_id']}/decide",
                 json={"approved": True, "edited_reply": "I rewrote this entirely."},
                 headers=auth(APPROVER_KEY))

    events = secured.get("/api/audit?limit=5", headers=auth(ADMIN_KEY)).json()["events"]
    assert events[0]["draft_edited"] is True, "newest first"
    assert events[1]["draft_edited"] is False


def test_every_decision_appends_exactly_one_entry(secured):
    """
    Counted per ticket rather than globally: these tests share a database, so
    a global count would depend on whatever ran before this.
    """
    approvals = secured.get("/api/approvals?limit=3", headers=auth(APPROVER_KEY)).json()
    decided_tickets = []
    for approval in approvals["approvals"][:3]:
        secured.post(f"/api/approvals/{approval['request_id']}/decide",
                     json={"approved": False}, headers=auth(APPROVER_KEY))
        decided_tickets.append(approval["ticket_id"])

    body = secured.get("/api/audit?limit=50", headers=auth(ADMIN_KEY)).json()
    decisions = [e for e in body["events"] if e["action"] == "approval.decided"]

    for ticket_id in decided_tickets:
        mine = [e for e in decisions if e["ticket_id"] == ticket_id]
        assert len(mine) == 1, f"{ticket_id} should have exactly one entry"
        assert mine[0]["approved"] is False


def test_only_an_admin_can_read_the_trail(secured):
    assert secured.get("/api/audit", headers=auth(APPROVER_KEY)).status_code == 403
    assert secured.get("/api/audit", headers=auth(ADMIN_KEY)).status_code == 200


def test_the_anonymous_principal_is_named_in_the_record_not_blank():
    """An audit entry reading "unknown" is worse than one that says why."""
    assert "unauthenticated" in ANONYMOUS.name
    assert ANONYMOUS.is_anonymous


# --------------------------------------------------------------------------- #
# A key list pasted into a hosting dashboard
#
# Render takes the variable's name and value in separate fields. Copying the
# line from `.env` -- which DEPLOYMENT.md pointed at -- puts `API_KEYS=` inside
# the value, and the service refused to start with "Malformed API_KEYS entry".
# --------------------------------------------------------------------------- #

_DIGEST = "276f47411e2c0515dc8d03ed66a6f6cb9c09ba1d60a19cfabca90d84e1fc4274"


@pytest.mark.parametrize("pasted", [
    f"{_DIGEST}:compose.admin:admin",
    f"API_KEYS={_DIGEST}:compose.admin:admin",
    f"api_keys={_DIGEST}:compose.admin:admin",
    f'API_KEYS="{_DIGEST}:compose.admin:admin"',
    f"API_KEYS='{_DIGEST}:compose.admin:admin'",
    f"  API_KEYS={_DIGEST}:compose.admin:admin  \n",
])
def test_the_whole_env_line_pasted_as_the_value_still_parses(pasted):
    from app.auth import parse_api_keys

    principals = parse_api_keys(pasted)
    assert list(principals) == [_DIGEST]
    assert principals[_DIGEST].name == "compose.admin"


@pytest.mark.parametrize("still_wrong", [
    "API_KEYS=not-a-digest:dana:admin",
    "API_KEYS=" + "a" * 64 + ":dana",
    "API_KEYS=" + "a" * 64 + ":dana:emperor",
])
def test_forgiving_the_prefix_does_not_forgive_a_bad_entry(still_wrong):
    """Only the paste wrapper is stripped. The entries are as strict as ever."""
    from app.auth import parse_api_keys

    with pytest.raises(ValueError):
        parse_api_keys(still_wrong)
