"""
API tests.

The client fixture runs the real lifespan, so these also prove the app starts,
loads the export and triages it -- which the previous version could not do at
all, since `app.main` raised ImportError on a missing LangChain module.
"""

from __future__ import annotations

import io
import json

import pytest
from fastapi.testclient import TestClient

from app.main import app


# --------------------------------------------------------------------------- #
# Startup
# --------------------------------------------------------------------------- #

def test_the_app_starts_and_loads_the_export(client):
    body = client.get("/api/health").json()
    assert body["status"] == "healthy"
    assert body["tickets_loaded"] > 0


def test_health_does_not_build_the_document_index(client):
    """Loading a 90 MB embedding model on a liveness probe is not acceptable."""
    assert client.get("/api/health").json()["documents"]["initialised"] is False


def test_the_thresholds_in_force_are_published(client):
    body = client.get("/api/config").json()
    assert body["max_auto_approval_value"] == 50.0
    assert body["order_system_connected"] is False


# --------------------------------------------------------------------------- #
# Tickets
# --------------------------------------------------------------------------- #

def test_tickets_are_listed_worst_first(client):
    tickets = client.get("/api/tickets?limit=25").json()["tickets"]
    severities = [t["severity"] for t in tickets]
    assert severities == sorted(severities, reverse=True)


def test_paging_returns_distinct_pages(client):
    first = client.get("/api/tickets?limit=5&offset=0").json()
    second = client.get("/api/tickets?limit=5&offset=5").json()
    assert first["total"] == second["total"]
    assert {t["id"] for t in first["tickets"]}.isdisjoint({t["id"] for t in second["tickets"]})


def test_an_over_large_limit_is_rejected_rather_than_served(client):
    assert client.get("/api/tickets?limit=100000").status_code == 422


def test_filtering_by_category_returns_only_that_category(client):
    body = client.get("/api/tickets?category=billing&limit=20").json()
    assert body["tickets"]
    assert all(t["category"] == "billing" for t in body["tickets"])


def test_filtering_by_route_returns_only_that_route(client):
    body = client.get("/api/tickets?route=auto_reply&limit=20").json()
    assert all(t["route"] == "auto_reply" for t in body["tickets"])


def test_duplicates_can_be_excluded(client):
    body = client.get("/api/tickets?include_duplicates=false&limit=50").json()
    assert all(t["duplicate_of"] is None for t in body["tickets"])


def test_a_severity_floor_is_respected(client):
    body = client.get("/api/tickets?min_severity=0.8&limit=50").json()
    assert all(t["severity"] >= 0.8 for t in body["tickets"])


def test_an_invalid_filter_value_is_rejected(client):
    assert client.get("/api/tickets?category=not_a_real_category").status_code == 422


def test_search_matches_message_text(client):
    body = client.get("/api/tickets?search=refund&limit=10").json()
    for ticket in body["tickets"]:
        haystack = " ".join(
            str(ticket.get(f) or "") for f in ("text", "subject", "customer_name", "order_ref")
        ).lower()
        assert "refund" in haystack


def test_a_single_ticket_can_be_fetched(client):
    first = client.get("/api/tickets?limit=1").json()["tickets"][0]
    fetched = client.get(f"/api/tickets/{first['id']}").json()
    assert fetched["id"] == first["id"]
    assert "route_reason" in fetched


def test_an_unknown_ticket_is_a_404(client):
    assert client.get("/api/tickets/NOPE").status_code == 404


# --------------------------------------------------------------------------- #
# Triage
# --------------------------------------------------------------------------- #

def test_the_overview_adds_up(client):
    body = client.get("/api/triage/overview").json()
    assert sum(body["category_breakdown"].values()) == body["total_tickets"]
    assert (
        body["auto_resolvable"] + body["needs_approval"] + body["escalated"] + body["no_action"]
        == body["total_tickets"]
    )
    assert body["data_quality"] is not None


def test_the_data_quality_report_is_served_with_an_interpretation(client):
    body = client.get("/api/triage/data-quality").json()
    assert body["report"]["total_rows"] > 0
    assert len(body["interpretation"]) >= 3


def test_the_startup_batch_result_is_available(client):
    result = client.get("/api/triage/batch").json()["result"]
    assert result["total_tickets"] > 0
    assert result["findings"]
    assert 0.0 <= result["automation_rate"] <= 1.0


def test_a_batch_can_be_re_run_over_a_subset(client):
    result = client.post("/api/triage/batch?limit=50").json()["result"]
    assert result["total_tickets"] == 50


# --------------------------------------------------------------------------- #
# Streaming
# --------------------------------------------------------------------------- #

def _events(response) -> list[dict]:
    return [
        json.loads(block[6:])
        for block in response.text.split("\n\n")
        if block.startswith("data: ")
    ]


def test_an_ad_hoc_complaint_streams_a_full_trace(client):
    response = client.post("/api/triage/stream", json={
        "text": "my parcel says delivered but nothing arrived, I was home all day",
        "subject": "NOT DELIVERED",
        "customer_name": "Dana Reed",
        "order_value": 30.0,
    })
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["x-accel-buffering"] == "no"

    events = _events(response)
    types = [e["type"] for e in events]
    assert types[0] == "status"
    assert types[-1] == "final"
    for expected in ("thought", "tool_result", "route", "draft"):
        assert expected in types


def test_an_ad_hoc_complaint_is_stored_and_retrievable(client):
    events = _events(client.post("/api/triage/stream", json={
        "text": "the box was crushed and the contents are broken", "order_value": 10.0,
    }))
    ticket_id = [e for e in events if e["type"] == "final"][0]["data"]["ticket_id"]
    assert client.get(f"/api/tickets/{ticket_id}").status_code == 200


def test_an_empty_complaint_is_rejected_by_validation(client):
    assert client.post("/api/triage/stream", json={"text": ""}).status_code == 422


def test_an_oversized_complaint_is_rejected(client):
    assert client.post(
        "/api/triage/stream", json={"text": "x" * 20_001}
    ).status_code == 422


def test_a_negative_order_value_is_rejected(client):
    assert client.post(
        "/api/triage/stream", json={"text": "late parcel", "order_value": -5}
    ).status_code == 422


def test_an_existing_ticket_can_be_streamed(client):
    ticket_id = client.get("/api/tickets?limit=1").json()["tickets"][0]["id"]
    response = client.post(f"/api/triage/ticket/{ticket_id}/stream")
    assert response.status_code == 200
    assert _events(response)[-1]["type"] == "final"


def test_streaming_an_unknown_ticket_is_a_404(client):
    assert client.post("/api/triage/ticket/NOPE/stream").status_code == 404


# --------------------------------------------------------------------------- #
# Approvals
# --------------------------------------------------------------------------- #

def test_the_approval_queue_is_populated_from_the_startup_batch(client):
    """
    The previous version reported hundreds of tickets needing review while
    /api/approvals/pending returned an empty list, because nothing ever wrote to
    the approval store.
    """
    body = client.get("/api/approvals?limit=5").json()
    assert body["total"] > 0
    assert body["approvals"]


def test_the_queue_is_ordered_by_value_at_stake(client):
    approvals = client.get("/api/approvals?limit=20").json()["approvals"]
    values = [a["value"] or 0.0 for a in approvals]
    assert values == sorted(values, reverse=True)


def test_every_queued_item_says_why_it_is_queued(client):
    for approval in client.get("/api/approvals?limit=20").json()["approvals"]:
        assert approval["reason"].strip()


def test_an_approval_can_be_decided_once(client):
    approval = client.get("/api/approvals?limit=1").json()["approvals"][0]
    response = client.post(
        f"/api/approvals/{approval['request_id']}/decide",
        json={"approved": True, "decided_by": "dana@support", "notes": "checked"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["approval"]["approved"] is True
    # The authenticated operator is recorded, not the name the client sent.
    # `decided_by` in the body is ignored on purpose: see app/auth.py.
    assert body["approval"]["decided_by"] == "suite.admin"
    assert "nothing was sent" in body["detail"]


def test_deciding_twice_is_refused_rather_than_overwriting(client):
    approval = client.get("/api/approvals?limit=2").json()["approvals"][-1]
    first = client.post(
        f"/api/approvals/{approval['request_id']}/decide",
        json={"approved": False, "decided_by": "first@support"},
    )
    assert first.status_code == 200

    second = client.post(
        f"/api/approvals/{approval['request_id']}/decide",
        json={"approved": True, "decided_by": "second@support"},
    )
    assert second.status_code == 409
    # The conflict names whoever really decided it first.
    assert "suite.admin" in second.json()["detail"]


def test_a_decided_approval_leaves_the_queue(client):
    approval = client.get("/api/approvals?limit=4").json()["approvals"][-1]
    client.post(
        f"/api/approvals/{approval['request_id']}/decide",
        json={"approved": True, "decided_by": "dana@support"},
    )
    pending = client.get("/api/approvals?pending_only=true&limit=500").json()["approvals"]
    assert approval["request_id"] not in {a["request_id"] for a in pending}


def test_deciding_an_unknown_approval_is_a_404(client):
    assert client.post(
        "/api/approvals/NOPE/decide", json={"approved": True}
    ).status_code == 404


# --------------------------------------------------------------------------- #
# Replies
# --------------------------------------------------------------------------- #

def test_recording_a_reply_does_not_claim_it_was_delivered(client):
    """There is no mail provider, and the response must say so."""
    ticket_id = client.get("/api/tickets?limit=1").json()["tickets"][0]["id"]
    body = client.post(
        f"/api/tickets/{ticket_id}/reply", json={"body": "Hi, we are looking into this."}
    ).json()
    assert body["recorded"] is True
    assert body["delivered"] is False
    assert "No mail provider" in body["detail"]


def test_replying_to_an_unknown_ticket_is_a_404(client):
    assert client.post("/api/tickets/NOPE/reply", json={"body": "hello"}).status_code == 404


# --------------------------------------------------------------------------- #
# Document uploads
# --------------------------------------------------------------------------- #

def test_an_unsupported_file_type_is_refused(client):
    response = client.post(
        "/api/rag/upload",
        files={"file": ("notes.docx", io.BytesIO(b"abc"), "application/octet-stream")},
    )
    assert response.status_code == 415


def test_an_empty_file_is_refused(client):
    response = client.post(
        "/api/rag/upload", files={"file": ("empty.csv", io.BytesIO(b""), "text/csv")}
    )
    assert response.status_code == 400


def test_a_path_traversal_filename_cannot_escape_the_upload_directory(client, tmp_path):
    """A filename of "../../x.csv" must not be used to build a path."""
    response = client.post(
        "/api/rag/upload",
        files={"file": ("../../escaped.csv", io.BytesIO(b"a,b\n1,2\n"), "text/csv")},
    )
    # Either accepted under a safe generated name, or refused; never written out.
    assert response.status_code in (200, 400, 415)
    assert not (tmp_path.parent / "escaped.csv").exists()


def test_querying_with_an_empty_string_is_rejected(client):
    assert client.post("/api/rag/query", json={"query": ""}).status_code == 422


def test_listing_documents_works_on_an_empty_index(client):
    body = client.get("/api/rag/documents").json()
    assert body["total_count"] == len(body["documents"])


def test_deleting_an_unknown_document_is_a_404(client):
    assert client.delete("/api/rag/documents/nope").status_code == 404
