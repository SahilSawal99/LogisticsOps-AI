"""
Request correlation, and the atomicity of a decision and its audit entry.

Two properties that are easy to assume and easy to lose:

  every log line and every audit entry carries the request that caused it, so
  "what happened to C101732 at 14:02" is a lookup rather than an inference;

  an approved refund can never exist without a record of who approved it,
  because the two are one transaction.

The second used to be false. The file-backed audit appended after the decision
had already committed, so a crash in between left the refund approved and
unattributed.
"""

from __future__ import annotations

import json
import logging

import pytest
from fastapi.testclient import TestClient

from app.logging_config import (
    JsonFormatter,
    RequestIdFilter,
    TextFormatter,
    new_request_id,
    request_id_var,
)


# --------------------------------------------------------------------------- #
# Request correlation
# --------------------------------------------------------------------------- #

def test_a_response_carries_the_request_id(client):
    response = client.get("/api/health")
    assert response.headers.get("X-Request-ID")


def test_an_upstream_request_id_is_honoured(client):
    """A trace that starts at a load balancer should stay one trace."""
    response = client.get("/api/health", headers={"X-Request-ID": "lb-abc123"})
    assert response.headers["X-Request-ID"] == "lb-abc123"


@pytest.mark.parametrize(
    "hostile",
    [
        "abc\r\nX-Injected: yes",   # header/log injection
        "../../etc/passwd",
        "a" * 500,                   # unbounded length
        "<script>alert(1)</script>",
    ],
)
def test_a_hostile_request_id_is_sanitised(client, hostile):
    """
    It is echoed into a header, written into log lines and stored in a
    database column, so it must not be able to carry a line break or run long.
    """
    response = client.get("/api/health", headers={"X-Request-ID": hostile})
    returned = response.headers["X-Request-ID"]
    assert len(returned) <= 64
    assert all(c.isalnum() or c in "-_" for c in returned)


def test_each_request_gets_its_own_id(client):
    first = client.get("/api/health").headers["X-Request-ID"]
    second = client.get("/api/health").headers["X-Request-ID"]
    assert first != second


def test_generated_ids_are_unique_and_short():
    ids = {new_request_id() for _ in range(1000)}
    assert len(ids) == 1000
    assert all(len(i) == 16 for i in ids)


# --------------------------------------------------------------------------- #
# Log formatting
# --------------------------------------------------------------------------- #

def _record(**extra) -> logging.LogRecord:
    record = logging.LogRecord(
        name="app.test", level=logging.INFO, pathname=__file__, lineno=1,
        msg="ticket %s routed", args=("C1",), exc_info=None,
    )
    for key, value in extra.items():
        setattr(record, key, value)
    RequestIdFilter().filter(record)
    return record


def test_json_lines_parse_and_carry_the_request_id():
    token = request_id_var.set("req-xyz")
    try:
        payload = json.loads(JsonFormatter().format(_record()))
    finally:
        request_id_var.reset(token)

    assert payload["request_id"] == "req-xyz"
    assert payload["message"] == "ticket C1 routed"
    assert payload["level"] == "INFO"


def test_extra_fields_become_their_own_json_fields():
    """`logger.info(..., extra={"ticket_id": x})` must be queryable, not prose."""
    payload = json.loads(JsonFormatter().format(_record(ticket_id="C101732")))
    assert payload["ticket_id"] == "C101732"


def test_outside_a_request_the_id_is_a_placeholder_not_a_crash():
    """Plenty of logging happens at startup, outside any request."""
    assert json.loads(JsonFormatter().format(_record()))["request_id"] == "-"


def test_the_text_format_puts_the_id_where_the_eye_finds_it():
    token = request_id_var.set("req-abc")
    try:
        line = TextFormatter().format(_record())
    finally:
        request_id_var.reset(token)
    assert "[req-abc]" in line


# --------------------------------------------------------------------------- #
# Atomicity
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
async def test_a_failed_audit_write_rolls_the_decision_back(monkeypatch):
    """
    The property the file-backed trail could not have.

    If the audit entry cannot be written, the approval must not be recorded
    either — an approved refund with nobody's name against it is worse than a
    failed request, which the operator can simply retry.
    """
    from app import db
    from app.audit import AuditLog
    from app.db_models import Base
    from app.schemas import ComplaintTicket, IssueCategory, RouteDecision, TicketStatus
    from app.store import TicketStore

    db.reset_for_tests()
    engine = db.get_engine()
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)
        await connection.run_sync(Base.metadata.create_all)

    store = TicketStore()
    await store.upsert_many([
        ComplaintTicket(
            id="T-ATOMIC", text="my parcel never arrived at all",
            order_ref="ORD1", order_value=99.0,
            category=IssueCategory.MISSING_DELIVERY,
            status=TicketStatus.NEEDS_APPROVAL,
            route=RouteDecision.HUMAN_APPROVAL,
            route_reason="Needs a person.",
        )
    ])
    await store.seed_approvals_from_tickets()
    pending, _ = await store.query_approvals()
    request_id = pending[0].request_id

    def explode(*_args, **_kwargs):
        raise RuntimeError("audit storage is unavailable")

    monkeypatch.setattr(AuditLog, "record_in_session", staticmethod(explode))

    with pytest.raises(RuntimeError, match="audit storage"):
        await store.decide_approval(
            request_id, approved=True, decided_by="dana",
            decided_by_role="approver", notes=None, edited_reply=None,
        )

    # Nothing may have survived: not the decision, not the ticket's new status.
    approval = await store.get_approval(request_id)
    assert approval.decided is False, "the decision must not outlive its audit entry"
    assert approval.decided_by is None

    ticket = await store.get("T-ATOMIC")
    assert ticket.status == TicketStatus.NEEDS_APPROVAL

    await db.dispose_engine()


@pytest.mark.asyncio
async def test_the_decision_and_its_entry_commit_together(monkeypatch):
    """The other half: on success, both are there."""
    from app import db
    from app.audit import AuditLog
    from app.db_models import Base
    from app.schemas import ComplaintTicket, IssueCategory, RouteDecision, TicketStatus
    from app.store import TicketStore

    db.reset_for_tests()
    engine = db.get_engine()
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)
        await connection.run_sync(Base.metadata.create_all)

    store = TicketStore()
    await store.upsert_many([
        ComplaintTicket(
            id="T-OK", text="my parcel never arrived at all",
            order_ref="ORD2", order_value=12.0,
            category=IssueCategory.MISSING_DELIVERY,
            status=TicketStatus.NEEDS_APPROVAL,
            route=RouteDecision.HUMAN_APPROVAL,
            route_reason="Needs a person.",
        )
    ])
    await store.seed_approvals_from_tickets()
    pending, _ = await store.query_approvals()

    await store.decide_approval(
        pending[0].request_id, approved=True, decided_by="dana",
        decided_by_role="approver", notes="fine", edited_reply=None,
    )

    entries = await AuditLog().for_ticket("T-OK")
    assert len(entries) == 1
    assert entries[0]["actor"] == "dana"
    assert entries[0]["approved"] is True
    assert (await store.get("T-OK")).status == TicketStatus.AUTO_RESOLVED

    await db.dispose_engine()


def test_the_suite_never_holds_a_real_model_key():
    """
    The app's LLM client is built when `app.main` is imported, during
    collection. If it ever sees a real key, every test message the rules cannot
    classify becomes a real, billed provider call -- which happened. This pins
    that the client the app actually uses has no key.
    """
    import app.main as main

    assert main.agent.llm.enabled is False
    assert main.chat_service._agent.llm.enabled is False
