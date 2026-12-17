"""
Tests for the routing policy.

This is the code that decides whether a machine replies to a customer with no
human in the loop, so every branch is covered, and so is the priority order
between them.
"""

from __future__ import annotations

import pytest

from app.config import Settings
from app.policy import route
from app.schemas import (
    ComplaintTicket,
    DataIssue,
    IssueCategory,
    RouteDecision,
)


@pytest.fixture
def settings() -> Settings:
    return Settings(
        max_auto_approval_value=50.0,
        severity_escalation_threshold=0.80,
        min_classification_confidence=0.35,
    )


def make_ticket(**overrides) -> ComplaintTicket:
    """An otherwise auto-replyable ticket, so each test changes one thing."""
    defaults = dict(
        id="T1",
        text="my parcel is late and tracking has not updated",
        category=IssueCategory.TRACKING_DELAY,
        classification_confidence=0.9,
        severity=0.3,
        order_ref="ORD123456",
        order_value=20.0,
        currency="USD",
        language="en",
        data_issues=[],
        severity_drivers=[],
    )
    defaults.update(overrides)
    return ComplaintTicket(**defaults)


def test_the_baseline_ticket_auto_replies(settings):
    decision, reason = route(make_ticket(), settings)
    assert decision == RouteDecision.AUTO_REPLY
    assert "commits no refund" in reason


# --------------------------------------------------------------------------- #
# Blocking conditions
# --------------------------------------------------------------------------- #

def test_an_empty_message_goes_to_a_person(settings):
    decision, reason = route(make_ticket(text="   "), settings)
    assert decision == RouteDecision.HUMAN_ESCALATION
    assert "empty" in reason.lower()


def test_a_non_complaint_needs_no_action(settings):
    decision, _ = route(
        make_ticket(category=IssueCategory.NOT_A_COMPLAINT, text="thanks, great service"),
        settings,
    )
    assert decision == RouteDecision.NO_ACTION


def test_an_autoreply_needs_no_action(settings):
    decision, _ = route(make_ticket(data_issues=[DataIssue.AUTOREPLY]), settings)
    assert decision == RouteDecision.NO_ACTION


def test_an_unclassified_ticket_goes_to_a_person(settings):
    decision, reason = route(
        make_ticket(category=IssueCategory.UNCLASSIFIED, classification_confidence=0.2),
        settings,
    )
    assert decision == RouteDecision.HUMAN_ESCALATION
    assert "could not classify" in reason


def test_a_ticket_with_no_category_at_all_goes_to_a_person(settings):
    decision, _ = route(make_ticket(category=None), settings)
    assert decision == RouteDecision.HUMAN_ESCALATION


def test_high_severity_escalates_regardless_of_value(settings):
    decision, reason = route(make_ticket(severity=0.85, order_value=1.0), settings)
    assert decision == RouteDecision.HUMAN_ESCALATION
    assert "0.85" in reason


def test_severity_exactly_at_the_threshold_escalates(settings):
    """The threshold is inclusive: 0.80 with a 0.80 threshold goes to a human."""
    decision, _ = route(make_ticket(severity=0.80), settings)
    assert decision == RouteDecision.HUMAN_ESCALATION


def test_severity_just_below_the_threshold_does_not_escalate(settings):
    decision, _ = route(make_ticket(severity=0.79), settings)
    assert decision == RouteDecision.AUTO_REPLY


@pytest.mark.parametrize("driver", [
    "safety or injury", "legal or chargeback threat", "churn threat",
])
def test_safety_legal_and_churn_signals_always_reach_a_person(settings, driver):
    """These outrank a low severity score and a tiny order value."""
    decision, reason = route(
        make_ticket(severity=0.1, order_value=1.0, severity_drivers=[driver]), settings
    )
    assert decision == RouteDecision.HUMAN_ESCALATION
    assert driver in reason


def test_a_non_english_complaint_goes_to_a_person(settings):
    decision, reason = route(
        make_ticket(language="es", data_issues=[DataIssue.NON_ENGLISH]), settings
    )
    assert decision == RouteDecision.HUMAN_ESCALATION
    assert "es" in reason


# --------------------------------------------------------------------------- #
# The money gate: on the committed remedy, not the order's value
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("category", [
    IssueCategory.TRACKING_DELAY,
    IssueCategory.BILLING,
])
def test_a_reply_that_commits_no_money_auto_sends_on_an_expensive_order(settings, category):
    """
    The point of the remedy gate.

    A reply that only promises to investigate carries no financial risk, so the
    order being worth $5,000 is irrelevant. Gating this on order value is what
    put 93% of the inbox into a review queue in the first version.
    """
    decision, _ = route(make_ticket(category=category, order_value=5000.0), settings)
    assert decision == RouteDecision.AUTO_REPLY


@pytest.mark.parametrize("category", [
    IssueCategory.MISSING_DELIVERY,
    IssueCategory.DAMAGED_GOODS,
])
def test_a_reply_offering_a_refund_is_gated_on_value(settings, category):
    cheap, _ = route(make_ticket(category=category, order_value=20.0), settings)
    assert cheap == RouteDecision.AUTO_REPLY

    expensive, reason = route(make_ticket(category=category, order_value=200.0), settings)
    assert expensive == RouteDecision.HUMAN_APPROVAL
    assert "refund or replacement" in reason


def test_a_value_exactly_at_the_limit_is_allowed(settings):
    decision, _ = route(
        make_ticket(category=IssueCategory.DAMAGED_GOODS, order_value=50.0), settings
    )
    assert decision == RouteDecision.AUTO_REPLY


def test_a_value_a_penny_over_the_limit_is_not(settings):
    decision, _ = route(
        make_ticket(category=IssueCategory.DAMAGED_GOODS, order_value=50.01), settings
    )
    assert decision == RouteDecision.HUMAN_APPROVAL


def test_an_unknown_value_is_treated_as_unbounded_not_as_small(settings):
    """
    The most important single assertion in this file.

    The first version invented a value with random.uniform(25, 150) when it could
    not parse one, so an unreadable amount had a chance of auto-approving a
    refund of any size. Unknown must mean "a person decides".
    """
    decision, reason = route(
        make_ticket(category=IssueCategory.DAMAGED_GOODS, order_value=None), settings
    )
    assert decision == RouteDecision.HUMAN_APPROVAL
    assert "unknown" in reason


def test_an_unknown_value_still_auto_replies_when_no_money_is_committed(settings):
    decision, _ = route(
        make_ticket(category=IssueCategory.TRACKING_DELAY, order_value=None), settings
    )
    assert decision == RouteDecision.AUTO_REPLY


def test_a_capped_remedy_under_the_limit_auto_sends(settings):
    decision, _ = route(
        make_ticket(category=IssueCategory.ADDRESS_ISSUE, order_value=900.0), settings
    )
    assert decision == RouteDecision.AUTO_REPLY


def test_a_capped_remedy_above_the_limit_needs_approval():
    """Lower the limit below the address-correction fee and the gate must fire."""
    tight = Settings(max_auto_approval_value=1.0)
    decision, reason = route(make_ticket(category=IssueCategory.ADDRESS_ISSUE), tight)
    assert decision == RouteDecision.HUMAN_APPROVAL
    assert "commits up to 3.99" in reason


def test_a_missing_order_reference_needs_a_human_glance(settings):
    decision, reason = route(make_ticket(order_ref=None), settings)
    assert decision == RouteDecision.HUMAN_APPROVAL
    assert "order reference" in reason


# --------------------------------------------------------------------------- #
# Priority order between rules
# --------------------------------------------------------------------------- #

def test_an_empty_body_outranks_everything_else(settings):
    decision, reason = route(
        make_ticket(text="", category=IssueCategory.NOT_A_COMPLAINT,
                    severity_drivers=["safety or injury"]),
        settings,
    )
    assert decision == RouteDecision.HUMAN_ESCALATION
    assert "empty" in reason.lower()


def test_not_a_complaint_outranks_a_severity_signal(settings):
    """Spam shouting about lawyers is still spam, and needs no remedy."""
    decision, _ = route(
        make_ticket(category=IssueCategory.NOT_A_COMPLAINT,
                    severity_drivers=["legal or chargeback threat"]),
        settings,
    )
    assert decision == RouteDecision.NO_ACTION


def test_a_safety_signal_outranks_an_unclassified_category(settings):
    decision, reason = route(
        make_ticket(category=IssueCategory.UNCLASSIFIED,
                    severity_drivers=["safety or injury"]),
        settings,
    )
    assert decision == RouteDecision.HUMAN_ESCALATION
    assert "safety" in reason


def test_escalation_outranks_the_money_gate(settings):
    """A furious customer is escalated, not queued for a value decision."""
    decision, _ = route(
        make_ticket(category=IssueCategory.DAMAGED_GOODS, order_value=5000.0, severity=0.95),
        settings,
    )
    assert decision == RouteDecision.HUMAN_ESCALATION


# --------------------------------------------------------------------------- #
# Configuration and contract
# --------------------------------------------------------------------------- #

def test_raising_the_limit_lets_more_through():
    ticket = make_ticket(category=IssueCategory.DAMAGED_GOODS, order_value=200.0)
    assert route(ticket, Settings(max_auto_approval_value=50.0))[0] == RouteDecision.HUMAN_APPROVAL
    assert route(ticket, Settings(max_auto_approval_value=500.0))[0] == RouteDecision.AUTO_REPLY


def test_every_route_carries_a_non_empty_reason(settings):
    """The reason is shown to the agent picking the ticket up, so it must exist."""
    for ticket in (
        make_ticket(),
        make_ticket(text=""),
        make_ticket(category=IssueCategory.NOT_A_COMPLAINT),
        make_ticket(category=IssueCategory.UNCLASSIFIED),
        make_ticket(severity=0.9),
        make_ticket(category=IssueCategory.DAMAGED_GOODS, order_value=None),
        make_ticket(order_ref=None),
        make_ticket(language="de", data_issues=[DataIssue.NON_ENGLISH]),
    ):
        _, reason = route(ticket, settings)
        assert reason and reason.strip().endswith(".") and len(reason) > 20


def test_routing_is_deterministic(settings):
    ticket = make_ticket()
    assert len({route(ticket, settings) for _ in range(20)}) == 1
