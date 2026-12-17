"""Tests for the agent pipeline, the SSE stream and the batch run."""

from __future__ import annotations

import json

import pytest

from app.agent import TriageAgent, build_data_quality_report
from app.config import Settings
from app.ingest import row_to_ticket
from app.llm import LLMUnavailable
from app.schemas import (
    AgentStepStatus,
    DataIssue,
    IssueCategory,
    RouteDecision,
    TicketStatus,
)


@pytest.fixture
def agent() -> TriageAgent:
    return Settings and TriageAgent(Settings(openrouter_api_key=""))


def make_ticket(body: str, **overrides):
    row = {
        "complaint_id": "T1", "received_at": "2026-11-22 00:43:17", "channel": "email",
        "customer_name": "Dana Reed", "customer_email": "dana@example.com",
        "subject": "", "body": body, "order_ref": "ORD123456", "order_value": "20.00",
    }
    row.update(overrides)
    return row_to_ticket(row, 1)


# --------------------------------------------------------------------------- #
# Single ticket
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
async def test_a_ticket_is_classified_routed_and_drafted(agent):
    ticket = make_ticket("my parcel is late and the tracking has not updated in days")
    response, updated = await agent.triage_ticket(ticket, "thread-1")

    assert response.classification is not None
    assert updated.category == IssueCategory.TRACKING_DELAY
    assert response.route == RouteDecision.AUTO_REPLY
    assert response.draft is not None
    assert response.final_response
    assert response.completed_at is not None


@pytest.mark.asyncio
async def test_every_step_in_the_trace_finishes(agent):
    _, _ = await agent.triage_ticket(make_ticket("the box arrived crushed"), "t")
    response, _ = await agent.triage_ticket(make_ticket("the box arrived crushed"), "t")
    assert response.thoughts
    for thought in response.thoughts:
        assert thought.status == AgentStepStatus.COMPLETED
        for call in thought.tool_calls:
            assert call.status == AgentStepStatus.COMPLETED
            assert call.duration_ms is not None


@pytest.mark.asyncio
async def test_the_trace_records_the_evidence_the_decision_rested_on(agent):
    response, _ = await agent.triage_ticket(
        make_ticket("my parcel never arrived but it says delivered"), "t"
    )
    assert response.evidence["order_status"]["source"] == "stub"
    assert response.evidence["policy"]["found"] >= 1
    assert response.evidence["classification_signals"]


@pytest.mark.asyncio
async def test_a_ticket_needing_a_person_produces_an_approval_request(agent):
    ticket = make_ticket("the item arrived smashed to pieces", order_value="400.00")
    response, updated = await agent.triage_ticket(ticket, "t")
    assert response.requires_approval is True
    assert response.approval_request is not None
    assert response.approval_request.value == 400.00
    assert updated.status == TicketStatus.NEEDS_APPROVAL


@pytest.mark.asyncio
async def test_an_auto_reply_produces_no_approval_request(agent):
    response, _ = await agent.triage_ticket(
        make_ticket("my parcel is late, the tracking has not moved"), "t"
    )
    assert response.requires_approval is False
    assert response.approval_request is None


@pytest.mark.asyncio
async def test_a_non_complaint_is_closed_without_a_draft(agent):
    response, updated = await agent.triage_ticket(
        make_ticket("just wanted to say thank you, the driver was lovely"), "t"
    )
    assert response.route == RouteDecision.NO_ACTION
    assert response.draft is None
    assert updated.status == TicketStatus.CLOSED_NO_ACTION


@pytest.mark.asyncio
async def test_an_empty_complaint_is_escalated_not_crashed(agent):
    response, updated = await agent.triage_ticket(make_ticket(""), "t")
    assert response.route == RouteDecision.HUMAN_ESCALATION
    assert updated.status == TicketStatus.ESCALATED


@pytest.mark.asyncio
async def test_triage_is_reproducible(agent):
    def fresh():
        return make_ticket("the box arrived crushed and I want a refund")

    first, _ = await agent.triage_ticket(fresh(), "a")
    second, _ = await agent.triage_ticket(fresh(), "b")
    assert first.route == second.route
    assert first.classification == second.classification
    assert first.draft.body == second.draft.body  # type: ignore[union-attr]


# --------------------------------------------------------------------------- #
# SSE framing
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
async def test_the_stream_is_correctly_framed_sse(agent):
    """
    The previous version yielded `f"data: {chunk}"` with no terminator, so the
    browser's EventSource never fired an event: every message ran into the next.
    """
    chunks = [c async for c in agent.stream_ticket(make_ticket("my parcel is late"), "t")]
    assert chunks
    for chunk in chunks:
        assert chunk.startswith("data: ")
        assert chunk.endswith("\n\n")
        json.loads(chunk[6:].strip())  # must be one parseable JSON object


@pytest.mark.asyncio
async def test_the_stream_ends_with_a_final_event(agent):
    chunks = [c async for c in agent.stream_ticket(make_ticket("my parcel is late"), "t")]
    events = [json.loads(c[6:].strip()) for c in chunks]
    assert events[0]["type"] == "status"
    assert events[-1]["type"] == "final"


@pytest.mark.asyncio
async def test_the_stream_is_json_serialisable_including_datetimes(agent):
    """Datetimes in the trace must not break serialisation mid-stream."""
    chunks = [c async for c in agent.stream_ticket(
        make_ticket("the box arrived crushed", order_value="500.00"), "t")]
    for chunk in chunks:
        json.loads(chunk[6:].strip())


@pytest.mark.asyncio
async def test_a_failure_mid_stream_is_reported_to_the_client(agent, monkeypatch):
    """A broken step must produce an error event, not a silently truncated stream."""
    def boom(*_args, **_kwargs):
        raise RuntimeError("routing policy blew up")

    monkeypatch.setattr("app.agent.route", boom)
    chunks = [c async for c in agent.stream_ticket(make_ticket("my parcel is late"), "t")]
    events = [json.loads(c[6:].strip()) for c in chunks]
    assert events[-1]["type"] == "error"
    assert "routing policy blew up" in events[-1]["message"]


@pytest.mark.asyncio
async def test_a_failing_tool_is_recorded_on_the_trace_and_does_not_abort(agent, monkeypatch):
    async def boom(*_args, **_kwargs):
        raise RuntimeError("lookup timed out")

    monkeypatch.setattr("app.tools.get_order_status", boom)
    monkeypatch.setattr("app.agent.tools.get_order_status", boom)

    response, _ = await agent.triage_ticket(make_ticket("my parcel is late"), "t")
    failed = [
        c for t in response.thoughts for c in t.tool_calls
        if c.status == AgentStepStatus.FAILED
    ]
    assert failed and "lookup timed out" in (failed[0].error or "")
    assert response.route is not None, "the pipeline should still reach a decision"


# --------------------------------------------------------------------------- #
# The LLM path
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
async def test_no_llm_call_is_made_when_no_key_is_configured(agent, monkeypatch):
    async def fail(*_a, **_k):
        raise AssertionError("the LLM must not be called without a key")

    monkeypatch.setattr(agent.llm, "classify", fail)
    response, _ = await agent.triage_ticket(make_ticket("asdfgh qwerty zxcvbn"), "t")
    assert response.classification is not None
    assert response.classification.method == "rules"


@pytest.mark.asyncio
async def test_a_confident_rule_result_does_not_consult_the_llm(monkeypatch):
    """Only the ~9% the rules abstain on should cost a call."""
    agent = TriageAgent(Settings(openrouter_api_key="test-key"))

    async def fail(*_a, **_k):
        raise AssertionError("the LLM should not be consulted for a confident result")

    monkeypatch.setattr(agent.llm, "classify", fail)
    await agent.triage_ticket(make_ticket("the box arrived crushed and broken"), "t")


@pytest.mark.asyncio
async def test_an_llm_failure_leaves_the_rule_result_standing(monkeypatch):
    """A provider outage must degrade quality, not break the pipeline."""
    agent = TriageAgent(Settings(openrouter_api_key="test-key"))

    async def boom(*_a, **_k):
        raise LLMUnavailable("provider down")

    monkeypatch.setattr(agent.llm, "classify", boom)
    ticket = make_ticket("hello I have a question about the thing")
    response, updated = await agent.triage_ticket(ticket, "t")

    assert response.classification.category == IssueCategory.UNCLASSIFIED  # type: ignore[union-attr]
    assert response.route == RouteDecision.HUMAN_ESCALATION
    assert "provider down" in updated.metadata["llm_error"]


@pytest.mark.asyncio
async def test_the_llm_can_rescue_a_ticket_the_rules_abstained_on(monkeypatch):
    from app.schemas import Classification

    agent = TriageAgent(Settings(openrouter_api_key="test-key"))

    async def answer(*_a, **_k):
        return Classification(
            category=IssueCategory.BILLING, confidence=0.9, severity=0.0, method="llm"
        )

    monkeypatch.setattr(agent.llm, "classify", answer)
    response, updated = await agent.triage_ticket(
        make_ticket("hello I have a question about the thing"), "t"
    )
    assert updated.category == IssueCategory.BILLING
    assert response.classification.method == "llm"  # type: ignore[union-attr]


@pytest.mark.asyncio
async def test_the_deterministic_severity_survives_an_llm_classification(monkeypatch):
    """The model is not asked to judge severity, so the rules' value must stand."""
    from app.schemas import Classification

    agent = TriageAgent(Settings(openrouter_api_key="test-key"))

    async def answer(*_a, **_k):
        return Classification(
            category=IssueCategory.BILLING, confidence=0.9, severity=0.0, method="llm"
        )

    monkeypatch.setattr(agent.llm, "classify", answer)
    _, updated = await agent.triage_ticket(
        make_ticket("I am contacting my lawyer about the thing we discussed"), "t"
    )
    assert updated.severity > 0.3
    assert "legal or chargeback threat" in updated.severity_drivers


@pytest.mark.asyncio
async def test_an_unsure_llm_does_not_override_an_abstention(monkeypatch):
    from app.schemas import Classification

    agent = TriageAgent(Settings(openrouter_api_key="test-key"))

    async def unsure(*_a, **_k):
        return Classification(
            category=IssueCategory.BILLING, confidence=0.05, severity=0.0, method="llm"
        )

    monkeypatch.setattr(agent.llm, "classify", unsure)
    _, updated = await agent.triage_ticket(
        make_ticket("hello I have a question about the thing"), "t"
    )
    assert updated.category == IssueCategory.UNCLASSIFIED
    assert "llm_also_unsure" in updated.metadata


# --------------------------------------------------------------------------- #
# Batch
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
async def test_the_batch_accounts_for_every_ticket(agent):
    tickets = [
        make_ticket("my parcel is late and tracking has not moved", complaint_id="A"),
        make_ticket("it arrived smashed", complaint_id="B", order_value="900.00"),
        make_ticket("thanks, lovely service", complaint_id="C"),
        make_ticket("", complaint_id="D"),
        make_ticket("I cut my hand on the broken glass", complaint_id="E"),
    ]
    result = await agent.run_batch(tickets)

    assert result.total_tickets == 5
    assert (
        result.auto_resolved + result.needs_approval + result.escalated + result.no_action
        == 5
    ), "every ticket must land in exactly one bucket"
    assert sum(result.route_breakdown.values()) == 5
    assert sum(result.category_breakdown.values()) == 5


@pytest.mark.asyncio
async def test_the_batch_reports_a_rate_and_a_duration(agent):
    result = await agent.run_batch([make_ticket("my parcel is late")])
    assert 0.0 <= result.automation_rate <= 1.0
    assert result.duration_seconds >= 0.0


@pytest.mark.asyncio
async def test_exposure_only_counts_values_that_could_be_read(agent):
    tickets = [
        make_ticket("it arrived smashed", complaint_id="A", order_value="100.00"),
        make_ticket("it arrived smashed", complaint_id="B", order_value=""),
    ]
    result = await agent.run_batch(tickets)
    assert result.exposure_by_category[IssueCategory.DAMAGED_GOODS.value] == 100.00


@pytest.mark.asyncio
async def test_an_empty_batch_does_not_divide_by_zero(agent):
    result = await agent.run_batch([])
    assert result.total_tickets == 0
    assert result.automation_rate == 0.0
    assert result.mean_severity == 0.0


@pytest.mark.asyncio
async def test_the_batch_groups_the_reasons_humans_are_needed(agent):
    tickets = [
        make_ticket("it arrived smashed", complaint_id=f"T{i}", order_value="900.00")
        for i in range(3)
    ]
    result = await agent.run_batch(tickets)
    # Three tickets differing only in id must collapse to one grouped reason.
    assert len(result.human_required) == 1
    assert result.human_required[0].startswith("3 tickets:")


# --------------------------------------------------------------------------- #
# Data quality report
# --------------------------------------------------------------------------- #

def test_the_data_quality_report_counts_the_defects_it_found():
    tickets = [
        make_ticket("my parcel is late", complaint_id="A"),
        make_ticket("", complaint_id="B"),
        make_ticket("where is it", complaint_id="C", order_ref="", order_value=""),
    ]
    report = build_data_quality_report(tickets)

    assert report.total_rows == 3
    assert report.empty_bodies == 1
    assert report.issue_counts[DataIssue.NO_ORDER_VALUE.value] >= 1
    assert 0.0 <= report.pct_without_order_ref <= 1.0


def test_the_data_quality_report_handles_an_empty_export():
    report = build_data_quality_report([])
    assert report.total_rows == 0
    assert report.pct_without_order_ref == 0.0


# --------------------------------------------------------------------------- #
# Startup must not spend the model allowance
#
# Every boot used to send the same ~60 rule-abstained tickets to the model:
# 60 to 64 calls per start, measured. A free OpenRouter account gets 50 a day,
# and a host that sleeps when idle boots on every wake -- so the allowance was
# gone before any customer typed, and every chat reply fell back to a template.
# --------------------------------------------------------------------------- #

def _abstaining_tickets(n: int = 6):
    # Too vague for the rules to place, so each one wants a second opinion.
    return [
        make_ticket("hello I have a question about the thing", complaint_id=f"V{i}")
        for i in range(n)
    ]


@pytest.mark.asyncio
async def test_a_batch_without_the_model_never_calls_it(monkeypatch):
    from app.schemas import Classification

    agent = TriageAgent(Settings(openrouter_api_key="test-key"))
    assert agent.llm.enabled, "the test means nothing unless the model is available"
    calls = 0

    async def counting(*_a, **_k):
        nonlocal calls
        calls += 1
        return Classification(
            category=IssueCategory.BILLING, confidence=0.9, severity=0.0, method="llm"
        )

    monkeypatch.setattr(agent.llm, "classify", counting)
    result = await agent.run_batch(_abstaining_tickets(), use_llm=False)

    assert calls == 0
    assert result.total_tickets == 6


@pytest.mark.asyncio
async def test_a_batch_with_the_model_still_asks_it_where_rules_abstain(monkeypatch):
    """The other half: the explicit batch keeps its second opinion."""
    from app.schemas import Classification

    agent = TriageAgent(Settings(openrouter_api_key="test-key"))
    calls = 0

    async def counting(*_a, **_k):
        nonlocal calls
        calls += 1
        return Classification(
            category=IssueCategory.BILLING, confidence=0.9, severity=0.0, method="llm"
        )

    monkeypatch.setattr(agent.llm, "classify", counting)
    await agent.run_batch(_abstaining_tickets(), use_llm=True)

    assert calls == 6


def test_startup_triage_is_rules_only_by_default():
    assert Settings.model_fields["llm_classify_on_startup"].default is False


def test_startup_passes_the_setting_to_the_batch(monkeypatch):
    """
    Not just a default that nothing reads: drive the real lifespan and see what
    the startup batch was actually asked to do.
    """
    from fastapi.testclient import TestClient

    from app import db
    from app.config import get_settings
    import app.main as main

    seen: dict[str, object] = {}
    real = main.agent.run_batch

    async def spy(tickets, **kwargs):
        seen.update(kwargs)
        return await real(tickets, **kwargs)

    monkeypatch.setattr(main.agent, "run_batch", spy)
    get_settings.cache_clear()
    db.reset_for_tests()
    with TestClient(main.app):
        pass
    db.reset_for_tests()

    assert seen.get("use_llm") is False
