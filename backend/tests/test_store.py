"""
The database-backed store.

The test that justifies the whole change is
`test_a_decision_survives_a_restart`. Before this, a deploy in the middle of a
shift silently reopened everything the support team had already worked: the
approvals were in a dict in one process.

These run on whatever `DATABASE_URL` conftest set -- SQLite by default, or
PostgreSQL via `TEST_DATABASE_URL`. The same assertions must hold on both, so
anything that only works because of SQLite's looseness fails here.
"""

from __future__ import annotations

import pytest

from app import db
from app.schemas import (
    ComplaintTicket,
    IssueCategory,
    ReplyDraft,
    RouteDecision,
    TicketStatus,
)
from app.store import TicketStore


@pytest.fixture
async def store():
    """A store over a schema created fresh for this test."""
    db.reset_for_tests()
    engine = db.get_engine()
    async with engine.begin() as connection:
        from app.db_models import Base

        await connection.run_sync(Base.metadata.drop_all)
        await connection.run_sync(Base.metadata.create_all)
    yield TicketStore()
    await db.dispose_engine()


def _ticket(ticket_id: str, **kw) -> ComplaintTicket:
    defaults = dict(
        id=ticket_id,
        source_row=int(ticket_id[-1]) if ticket_id[-1].isdigit() else 1,
        customer_name="Sam Lee",
        text="my parcel has not arrived and nobody will tell me anything",
        order_ref="ORD188600",
        order_value=42.50,
        category=IssueCategory.MISSING_DELIVERY,
        severity=0.5,
        status=TicketStatus.NEEDS_APPROVAL,
        route=RouteDecision.HUMAN_APPROVAL,
        route_reason="Needs a person.",
    )
    defaults.update(kw)
    return ComplaintTicket(**defaults)


# --------------------------------------------------------------------------- #
# The point of the exercise
# --------------------------------------------------------------------------- #

async def test_a_decision_survives_a_restart(store):
    """
    A restart is a new TicketStore over the same database. The decision, who
    made it, and the reply that went out must all still be there.
    """
    await store.upsert_many([_ticket("T-1")])
    await store.seed_approvals_from_tickets()
    pending, _ = await store.query_approvals()
    request_id = pending[0].request_id

    await store.decide_approval(
        request_id,
        approved=True,
        decided_by="dana.approver",
        notes="checked with the carrier",
        edited_reply="I have arranged a replacement for you today.",
    )

    # The process restarts.
    restarted = TicketStore()

    approval = await restarted.get_approval(request_id)
    assert approval is not None
    assert approval.decided is True
    assert approval.approved is True
    assert approval.decided_by == "dana.approver"
    assert approval.notes == "checked with the carrier"

    ticket = await restarted.get("T-1")
    assert ticket.status == TicketStatus.AUTO_RESOLVED
    assert "dana.approver" in ticket.route_reason

    replies = await restarted.replies_for("T-1")
    assert replies[0]["body"] == "I have arranged a replacement for you today."


async def test_reloading_the_export_does_not_reopen_decided_work(store):
    """
    Re-ingesting the export re-triages every ticket. A ticket a person has
    ruled on must keep its outcome, or every restart undoes the shift.
    """
    await store.upsert_many([_ticket("T-1"), _ticket("T-2")])
    await store.seed_approvals_from_tickets()
    pending, _ = await store.query_approvals()
    decided_on = next(a for a in pending if a.ticket_id == "T-1")
    await store.decide_approval(
        decided_on.request_id, approved=True, decided_by="dana", notes=None,
        edited_reply=None,
    )

    # The export is loaded again; triage says both still need a human.
    counts = await store.upsert_many([_ticket("T-1"), _ticket("T-2")])

    assert counts == {"inserted": 0, "refreshed": 1, "preserved": 1}
    assert (await store.get("T-1")).status == TicketStatus.AUTO_RESOLVED
    assert (await store.get("T-2")).status == TicketStatus.NEEDS_APPROVAL


async def test_reloading_still_refreshes_an_untouched_ticket(store):
    """Fixing the classifier and restarting must update what nobody has touched."""
    await store.upsert_many([_ticket("T-1", category=IssueCategory.BILLING)])
    await store.upsert_many([_ticket("T-1", category=IssueCategory.DAMAGED_GOODS)])
    assert (await store.get("T-1")).category == IssueCategory.DAMAGED_GOODS


async def test_seeding_approvals_twice_creates_no_duplicates(store):
    """Startup runs it every time; it has to be idempotent."""
    await store.upsert_many([_ticket("T-1"), _ticket("T-2")])
    assert await store.seed_approvals_from_tickets() == 2
    assert await store.seed_approvals_from_tickets() == 0
    _, total = await store.query_approvals()
    assert total == 2


async def test_a_decided_approval_is_not_reset_by_re_triage(store):
    await store.upsert_many([_ticket("T-1")])
    await store.seed_approvals_from_tickets()
    pending, _ = await store.query_approvals()
    await store.decide_approval(
        pending[0].request_id, approved=False, decided_by="dana", notes=None,
        edited_reply=None,
    )

    ticket = await store.get("T-1")
    await store.sync_approval_for(ticket, "new-thread")

    approval = await store.get_approval(pending[0].request_id)
    assert approval.decided is True
    assert approval.decided_by == "dana"


# --------------------------------------------------------------------------- #
# Querying
# --------------------------------------------------------------------------- #

async def test_tickets_come_back_worst_first(store):
    await store.upsert_many([
        _ticket("T-1", severity=0.2),
        _ticket("T-2", severity=0.9),
        _ticket("T-3", severity=0.5),
    ])
    page, total = await store.query(limit=10)
    assert total == 3
    assert [t.id for t in page] == ["T-2", "T-3", "T-1"]


async def test_filters_narrow_the_total_not_just_the_page(store):
    await store.upsert_many([
        _ticket("T-1", category=IssueCategory.BILLING),
        _ticket("T-2", category=IssueCategory.DAMAGED_GOODS),
        _ticket("T-3", category=IssueCategory.BILLING),
    ])
    page, total = await store.query(category=IssueCategory.BILLING, limit=1)
    assert total == 2, "the total must count matches, not rows returned"
    assert len(page) == 1


async def test_search_matches_the_fields_the_ui_offers(store):
    await store.upsert_many([
        _ticket("T-1", customer_name="Mei Chen", text="parcel is late"),
        _ticket("T-2", customer_name="Tom Garcia", text="charged me twice",
                order_ref="ORD999111"),
    ])
    for needle, expected in [
        ("mei", "T-1"),
        ("CHARGED", "T-2"),        # case-insensitive
        ("ord999111", "T-2"),      # order reference
    ]:
        page, total = await store.query(search=needle)
        assert total == 1 and page[0].id == expected, needle


async def test_duplicates_can_be_excluded(store):
    await store.upsert_many([
        _ticket("T-1"),
        _ticket("T-2", duplicate_of="T-1"),
    ])
    _, total = await store.query(include_duplicates=False)
    assert total == 1


async def test_paging_does_not_drop_or_repeat_a_ticket(store):
    await store.upsert_many([_ticket(f"T-{i}", severity=i / 10) for i in range(1, 8)])
    first, total = await store.query(limit=3, offset=0)
    second, _ = await store.query(limit=3, offset=3)
    third, _ = await store.query(limit=3, offset=6)
    seen = [t.id for t in first + second + third]
    assert total == 7
    assert len(set(seen)) == 7


# --------------------------------------------------------------------------- #
# Approvals queue
# --------------------------------------------------------------------------- #

async def test_the_queue_is_highest_value_first(store):
    await store.upsert_many([
        _ticket("T-1", order_value=10.0),
        _ticket("T-2", order_value=900.0),
        _ticket("T-3", order_value=100.0),
    ])
    await store.seed_approvals_from_tickets()
    pending, _ = await store.query_approvals()
    assert [a.ticket_id for a in pending] == ["T-2", "T-3", "T-1"]


async def test_an_unknown_value_sorts_last_not_first(store):
    """
    An unreadable order value must never jump the queue. It is not a small
    amount; it is an unknown one.
    """
    await store.upsert_many([
        _ticket("T-1", order_value=None),
        _ticket("T-2", order_value=5.0),
    ])
    await store.seed_approvals_from_tickets()
    pending, _ = await store.query_approvals()
    assert pending[-1].ticket_id == "T-1"


async def test_a_decided_approval_leaves_the_pending_queue(store):
    await store.upsert_many([_ticket("T-1")])
    await store.seed_approvals_from_tickets()
    pending, _ = await store.query_approvals()
    await store.decide_approval(
        pending[0].request_id, approved=True, decided_by="dana", notes=None,
        edited_reply=None,
    )
    _, pending_total = await store.query_approvals(pending_only=True)
    _, all_total = await store.query_approvals(pending_only=False)
    assert pending_total == 0
    assert all_total == 1


async def test_deciding_an_unknown_approval_raises(store):
    with pytest.raises(KeyError):
        await store.decide_approval(
            "no-such-id", approved=True, decided_by="dana", notes=None,
            edited_reply=None,
        )


async def test_an_edited_reply_is_marked_as_human_edited(store):
    await store.upsert_many([_ticket("T-1")])
    approval_draft = ReplyDraft(
        ticket_id="T-1", subject="Re: your order", body="original text",
    )
    await store.seed_approvals_from_tickets()
    pending, _ = await store.query_approvals()

    # Attach a draft the way the streaming path does.
    ticket = await store.get("T-1")
    await store.sync_approval_for(ticket, "t")
    from app.db_models import ApprovalRow

    async with store.sessionmaker.begin() as session:
        row = await session.get(ApprovalRow, pending[0].request_id)
        row.draft = approval_draft.model_dump(mode="json")

    updated = await store.decide_approval(
        pending[0].request_id, approved=True, decided_by="dana", notes=None,
        edited_reply="a person rewrote this",
    )
    assert updated.draft.body == "a person rewrote this"
    assert updated.draft.generated_by == "human_edited"


# --------------------------------------------------------------------------- #
# Aggregates
# --------------------------------------------------------------------------- #

async def test_the_overview_counts_match_the_tickets(store):
    await store.upsert_many([
        _ticket("T-1", route=RouteDecision.AUTO_REPLY, status=TicketStatus.AUTO_RESOLVED,
                category=IssueCategory.BILLING, severity=0.2),
        _ticket("T-2", route=RouteDecision.HUMAN_APPROVAL, severity=0.4),
        _ticket("T-3", route=RouteDecision.HUMAN_ESCALATION,
                status=TicketStatus.ESCALATED, severity=0.9),
    ])
    overview = await store.overview()
    assert overview.total_tickets == 3
    assert overview.auto_resolvable == 1
    assert overview.needs_approval == 1
    assert overview.escalated == 1
    assert overview.mean_severity == pytest.approx(0.5, abs=0.01)


async def test_an_empty_store_reports_zeroes_rather_than_dividing_by_zero(store):
    overview = await store.overview()
    assert overview.total_tickets == 0
    assert overview.mean_severity == 0.0


async def test_replies_come_back_in_the_order_they_were_recorded(store):
    await store.upsert_many([_ticket("T-1")])
    for body in ("first", "second", "third"):
        await store.record_reply("T-1", body)
    assert [r["body"] for r in await store.replies_for("T-1")] == [
        "first", "second", "third",
    ]


# --------------------------------------------------------------------------- #
# Customer history
#
# A customer on their third message about one order should not be answered as
# though it were their first. The data was always there; nothing read it.
# --------------------------------------------------------------------------- #

async def test_history_returns_this_customers_earlier_contacts(store):
    await store.upsert_many([
        _ticket("T-1", customer_email="mei@example.com", source_row=1),
        _ticket("T-2", customer_email="mei@example.com", source_row=2),
        _ticket("T-3", customer_email="someone.else@example.com", source_row=3),
    ])
    history = await store.customer_history(await store.get("T-2"))
    assert [h["ticket_id"] for h in history] == ["T-1"]


async def test_history_excludes_the_ticket_being_triaged(store):
    await store.upsert_many([_ticket("T-1", customer_email="mei@example.com")])
    assert await store.customer_history(await store.get("T-1")) == []


async def test_history_flags_contacts_about_the_same_order(store):
    """The distinction that changes how the reply opens."""
    await store.upsert_many([
        _ticket("T-1", customer_email="mei@example.com", order_ref="ORD1"),
        _ticket("T-2", customer_email="mei@example.com", order_ref="ORD2"),
        _ticket("T-3", customer_email="mei@example.com", order_ref="ORD1"),
    ])
    history = await store.customer_history(await store.get("T-3"))
    same = {h["ticket_id"]: h["same_order"] for h in history}
    assert same["T-1"] is True
    assert same["T-2"] is False


async def test_history_matches_on_name_when_there_is_no_email(store):
    """The honest limit of this export: it carries no customer ID."""
    await store.upsert_many([
        _ticket("T-1", customer_name="Mei Chen", customer_email=None),
        _ticket("T-2", customer_name="Mei Chen", customer_email=None),
    ])
    history = await store.customer_history(await store.get("T-2"))
    assert [h["ticket_id"] for h in history] == ["T-1"]


async def test_an_anonymous_ticket_has_no_history_rather_than_everyones(store):
    """
    The case that would be a data breach if it went wrong: a ticket with no
    name and no email must not match every other nameless ticket.
    """
    await store.upsert_many([
        _ticket("T-1", customer_name=None, customer_email=None),
        _ticket("T-2", customer_name=None, customer_email=None),
    ])
    assert await store.customer_history(await store.get("T-2")) == []


async def test_history_keeps_repeat_contacts_rather_than_deduplicating(store):
    """
    Chasing the same issue three times is the most useful thing to know
    before writing to someone, so repeats are the signal, not noise.
    """
    await store.upsert_many([
        _ticket("T-1", customer_email="mei@example.com", duplicate_of=None),
        _ticket("T-2", customer_email="mei@example.com", duplicate_of="T-1"),
        _ticket("T-3", customer_email="mei@example.com", duplicate_of="T-1"),
    ])
    history = await store.customer_history(await store.get("T-3"))
    assert len(history) == 2


async def test_history_is_capped(store):
    await store.upsert_many([
        _ticket(f"T-{i}", customer_email="mei@example.com") for i in range(1, 12)
    ])
    assert len(await store.customer_history(await store.get("T-11"), limit=3)) == 3
