"""
Tests for the deterministic tools.

The theme is that nothing here may be random, nothing may overstate what we know,
and the remedy table must stay in step with the templates it describes.
"""

from __future__ import annotations

import pytest

from app.schemas import ComplaintTicket, IssueCategory, RemedyType
from app.tools import (
    POLICIES,
    REMEDY_COMMITMENT,
    StubOrderSystem,
    draft_customer_reply,
    get_order_status,
    remedy_for,
    search_policy_docs,
)


# --------------------------------------------------------------------------- #
# Order lookup
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
async def test_the_same_order_always_returns_the_same_record():
    """
    Determinism is what makes the pipeline testable.

    The previous version chose the status, carrier, ETA and order value with
    random.choice and random.uniform on every call, so the same ticket produced a
    different answer each time it was triaged.
    """
    results = [await get_order_status("ORD123456") for _ in range(10)]
    assert all(r == results[0] for r in results)


@pytest.mark.asyncio
async def test_different_orders_return_different_records():
    a = await get_order_status("ORD111111")
    b = await get_order_status("ORD999999")
    assert a != b


@pytest.mark.asyncio
async def test_every_response_declares_itself_a_stub():
    """Nothing downstream may mistake this for a real lookup."""
    found = await get_order_status("ORD123456")
    not_found = await get_order_status(None)
    assert found["source"] == "stub"
    assert not_found["source"] == "stub"


@pytest.mark.asyncio
async def test_a_missing_order_reference_reports_not_found():
    for value in (None, ""):
        result = await get_order_status(value)
        assert result["found"] is False
        assert "error" in result


@pytest.mark.asyncio
async def test_the_stub_only_returns_statuses_it_declares():
    for ref in (f"ORD{i:06d}" for i in range(0, 2000, 97)):
        result = await get_order_status(ref)
        assert result["status"] in StubOrderSystem.STATUSES
        assert result["carrier"] in StubOrderSystem.CARRIERS


# --------------------------------------------------------------------------- #
# Policy lookup
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
@pytest.mark.parametrize("category", [
    IssueCategory.TRACKING_DELAY,
    IssueCategory.MISSING_DELIVERY,
    IssueCategory.DAMAGED_GOODS,
    IssueCategory.ADDRESS_ISSUE,
    IssueCategory.BILLING,
])
async def test_every_complaint_category_has_a_policy(category):
    result = await search_policy_docs(category)
    assert result["found"] >= 1
    assert all(r["id"].startswith("POL-") for r in result["results"])


@pytest.mark.asyncio
async def test_an_uncovered_category_returns_nothing_and_says_so():
    """
    The previous version returned every policy it had whenever nothing matched,
    and reported a 0.65 confidence for it, so an irrelevant policy was cited as
    evidence. Returning nothing with an explanation is the honest answer.
    """
    result = await search_policy_docs(IssueCategory.UNCLASSIFIED)
    assert result["found"] == 0
    assert result["results"] == []
    assert "human" in result["note"]


@pytest.mark.asyncio
async def test_policy_ids_are_unique():
    assert len(POLICIES) == len(set(POLICIES))


# --------------------------------------------------------------------------- #
# The remedy table must match the templates
# --------------------------------------------------------------------------- #

def test_every_category_with_a_template_has_a_remedy_declared():
    from app.tools import _TEMPLATES
    for category in _TEMPLATES:
        assert category in REMEDY_COMMITMENT, (
            f"{category.value} has a reply template but no declared remedy, so the "
            "approval gate would not know what it commits"
        )


def test_an_unknown_category_is_assumed_to_commit_everything():
    """Failing closed: an unrecognised category must not slip through the gate."""
    assert remedy_for(None)[0] == RemedyType.ORDER_VALUE
    assert remedy_for(IssueCategory.UNCLASSIFIED)[0] == RemedyType.ORDER_VALUE


@pytest.mark.parametrize("category", [
    IssueCategory.MISSING_DELIVERY,
    IssueCategory.DAMAGED_GOODS,
])
def test_templates_that_promise_a_remedy_are_declared_as_committing_value(category):
    """
    Guards the coupling directly.

    If someone edits one of these templates to promise a refund or replacement,
    the remedy table must say so, or the approval gate silently stops firing.
    """
    from app.tools import _TEMPLATES
    body = _TEMPLATES[category].lower()
    assert any(word in body for word in ("refund", "replacement", "resend"))
    assert REMEDY_COMMITMENT[category][0] == RemedyType.ORDER_VALUE


@pytest.mark.parametrize("category", [
    IssueCategory.TRACKING_DELAY,
    IssueCategory.BILLING,
])
def test_templates_declared_as_committing_nothing_do_not_promise_money(category):
    """
    The mirror of the test above, and the one that matters more.

    These replies are sent automatically whatever the order is worth, so their
    wording must not commit a refund. A template saying "we will refund you in
    full" with a NONE remedy would auto-send unlimited refunds.
    """
    from app.tools import _TEMPLATES
    body = _TEMPLATES[category].lower()
    assert REMEDY_COMMITMENT[category][0] == RemedyType.NONE
    for unconditional in (
        "we'll refund you in full",
        "we have refunded",
        "i've refunded",
        "i have processed a full refund",
        "i've processed a refund",
    ):
        assert unconditional not in body, (
            f"{category.value} commits no money per the remedy table, but its "
            f"template contains {unconditional!r}"
        )


# --------------------------------------------------------------------------- #
# Reply drafting
# --------------------------------------------------------------------------- #

def _ticket(**overrides) -> ComplaintTicket:
    defaults = dict(
        id="T1", text="my parcel is late", customer_name="Dana Reed",
        category=IssueCategory.TRACKING_DELAY, order_ref="ORD123456",
        order_value=20.0, subject="late",
    )
    defaults.update(overrides)
    return ComplaintTicket(**defaults)


@pytest.mark.asyncio
async def test_a_draft_uses_the_customers_first_name():
    draft = await draft_customer_reply(
        _ticket(), {"found": True}, {"results": []}, auto_send_eligible=True
    )
    assert draft.body.startswith("Hi Dana,")


@pytest.mark.asyncio
async def test_a_draft_without_a_name_does_not_say_hi_none():
    draft = await draft_customer_reply(
        _ticket(customer_name=None), {"found": True}, {"results": []},
        auto_send_eligible=True,
    )
    assert draft.body.startswith("Hello,")
    assert "None" not in draft.body


@pytest.mark.asyncio
async def test_a_draft_never_contains_an_unfilled_placeholder():
    for category in (
        IssueCategory.TRACKING_DELAY, IssueCategory.MISSING_DELIVERY,
        IssueCategory.DAMAGED_GOODS, IssueCategory.ADDRESS_ISSUE,
        IssueCategory.BILLING, IssueCategory.UNCLASSIFIED,
    ):
        draft = await draft_customer_reply(
            _ticket(category=category), await get_order_status("ORD123456"),
            await search_policy_docs(category), auto_send_eligible=False,
        )
        assert "{" not in draft.body and "}" not in draft.body
        assert "None" not in draft.body


@pytest.mark.asyncio
async def test_without_an_order_reference_the_draft_asks_for_one():
    """It must not assert a status for an order it could not identify."""
    draft = await draft_customer_reply(
        _ticket(order_ref=None), {"found": False}, {"results": []},
        auto_send_eligible=False,
    )
    assert "order number" in draft.body
    assert "I've found your order" not in draft.body


@pytest.mark.asyncio
async def test_a_failed_lookup_does_not_claim_a_status():
    draft = await draft_customer_reply(
        _ticket(), {"found": False, "error": "timeout"}, {"results": []},
        auto_send_eligible=False,
    )
    assert "can't pull up its current status" in draft.body


@pytest.mark.asyncio
async def test_auto_send_eligibility_comes_from_the_caller_not_the_draft():
    """
    The previous version derived this from `context.get("order_value")`, a key the
    caller never passed, so every draft was marked auto-sendable.
    """
    allowed = await draft_customer_reply(
        _ticket(), {"found": True}, {"results": []}, auto_send_eligible=True)
    blocked = await draft_customer_reply(
        _ticket(), {"found": True}, {"results": []}, auto_send_eligible=False)
    assert allowed.auto_send_eligible is True
    assert blocked.auto_send_eligible is False


@pytest.mark.asyncio
async def test_a_draft_cites_the_policy_it_relied_on():
    policy = await search_policy_docs(IssueCategory.DAMAGED_GOODS)
    draft = await draft_customer_reply(
        _ticket(category=IssueCategory.DAMAGED_GOODS), {"found": True}, policy,
        auto_send_eligible=False,
    )
    assert draft.citations == ["POL-DAMAGE-01"]


@pytest.mark.asyncio
async def test_a_second_issue_is_acknowledged_in_the_draft():
    draft = await draft_customer_reply(
        _ticket(category=IssueCategory.DAMAGED_GOODS,
                secondary_categories=[IssueCategory.BILLING]),
        {"found": True}, {"results": []}, auto_send_eligible=False,
    )
    assert "out of pocket" in draft.body


@pytest.mark.asyncio
async def test_an_unclassified_ticket_gets_a_handover_draft_that_cannot_auto_send():
    draft = await draft_customer_reply(
        _ticket(category=IssueCategory.UNCLASSIFIED), {"found": True}, {"results": []},
        auto_send_eligible=True,  # even when the caller allows it
    )
    assert draft.auto_send_eligible is False
    assert "colleague" in draft.body
