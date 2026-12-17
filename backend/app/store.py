"""
Ticket and approval storage, backed by a database.

This replaces the in-memory version, whose limits were real: state lived in one
process, a restart lost every approval decision and recorded reply, and every
query was a linear scan. All three are gone. Approvals survive a deploy, two
workers see the same data, and filtering happens in the database with indexes
behind it.

The method names are unchanged from the in-memory version, deliberately, so the
swap is visible in one file rather than spread through the API layer. They are
now `async`, which is the one thing callers had to change: a synchronous driver
in an async endpoint blocks the event loop for every other request in flight.

**What is derived and what is not.** Tickets are rebuilt from the export on
every start and can safely be overwritten. Approvals and replies are the record
of what a person decided and what a customer was told; `upsert_many` is written
to leave them alone, and to leave a decided ticket's status alone, so restarting
mid-shift does not reopen work the team has already done.
"""

from __future__ import annotations

import logging
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Iterable, Sequence

from sqlalchemy import delete, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .audit import AuditLog
from .db import get_sessionmaker
from .db_models import ApprovalRow, BatchResultRow, ReplyRow, TicketRow
from .schemas import (
    ApprovalRequest,
    BatchTriageResult,
    ComplaintTicket,
    DataIssue,
    DataQualityReport,
    IssueCategory,
    ReplyDraft,
    RouteDecision,
    TicketStatus,
    TriageOverview,
)

logger = logging.getLogger(__name__)

_HUMAN_ROUTES = (RouteDecision.HUMAN_APPROVAL, RouteDecision.HUMAN_ESCALATION)


def _now() -> datetime:
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------- #
# Row <-> model
# --------------------------------------------------------------------------- #
# Pydantic models stay the API's vocabulary and the ORM rows stay the
# database's. Mapping between them explicitly is a few lines of tedium that
# buys the freedom to change either one without the other noticing.


def _ticket_to_row(ticket: ComplaintTicket) -> dict[str, Any]:
    return {
        "id": ticket.id,
        "external_id": ticket.external_id,
        "source_row": ticket.source_row,
        "channel": ticket.channel,
        "customer_name": ticket.customer_name,
        "customer_email": ticket.customer_email,
        "subject": ticket.subject,
        "text": ticket.text,
        "raw_text": ticket.raw_text,
        "received_at": ticket.received_at,
        "order_ref": ticket.order_ref,
        "order_value": ticket.order_value,
        "currency": ticket.currency,
        "value_source": ticket.value_source,
        "language": ticket.language,
        "category": ticket.category.value if ticket.category else None,
        "secondary_categories": [c.value for c in ticket.secondary_categories],
        "classification_confidence": ticket.classification_confidence,
        "severity": ticket.severity,
        "severity_drivers": list(ticket.severity_drivers),
        "status": ticket.status.value,
        "route": ticket.route.value if ticket.route else None,
        "route_reason": ticket.route_reason,
        "data_issues": [i.value for i in ticket.data_issues],
        "dedupe_key": ticket.dedupe_key,
        "duplicate_of": ticket.duplicate_of,
        "ticket_metadata": ticket.metadata or {},
    }


def _row_to_ticket(row: TicketRow) -> ComplaintTicket:
    return ComplaintTicket(
        id=row.id,
        external_id=row.external_id,
        source_row=row.source_row,
        channel=row.channel,
        customer_name=row.customer_name,
        customer_email=row.customer_email,
        subject=row.subject,
        text=row.text,
        raw_text=row.raw_text,
        received_at=row.received_at,
        order_ref=row.order_ref,
        order_value=row.order_value,
        currency=row.currency,
        value_source=row.value_source,
        language=row.language,
        category=IssueCategory(row.category) if row.category else None,
        secondary_categories=[IssueCategory(c) for c in (row.secondary_categories or [])],
        classification_confidence=row.classification_confidence,
        severity=row.severity,
        severity_drivers=list(row.severity_drivers or []),
        status=TicketStatus(row.status),
        route=RouteDecision(row.route) if row.route else None,
        route_reason=row.route_reason,
        data_issues=[DataIssue(i) for i in (row.data_issues or [])],
        dedupe_key=row.dedupe_key,
        duplicate_of=row.duplicate_of,
        metadata=row.ticket_metadata or {},
    )


def _approval_to_row(approval: ApprovalRequest) -> dict[str, Any]:
    return {
        "request_id": approval.request_id,
        "thread_id": approval.thread_id,
        "ticket_id": approval.ticket_id,
        "action_type": approval.action_type,
        "action_details": approval.action_details or {},
        "reason": approval.reason,
        "value": approval.value,
        "currency": approval.currency,
        "draft": approval.draft.model_dump(mode="json") if approval.draft else None,
        "created_at": approval.created_at,
        "decided": approval.decided,
        "approved": approval.approved,
        "decided_at": approval.decided_at,
        "decided_by": approval.decided_by,
        "notes": approval.notes,
    }


def _row_to_approval(row: ApprovalRow) -> ApprovalRequest:
    return ApprovalRequest(
        request_id=row.request_id,
        thread_id=row.thread_id,
        ticket_id=row.ticket_id,
        action_type=row.action_type,
        action_details=row.action_details or {},
        reason=row.reason,
        value=row.value,
        currency=row.currency,
        draft=ReplyDraft(**row.draft) if row.draft else None,
        created_at=row.created_at,
        decided=row.decided,
        approved=row.approved,
        decided_at=row.decided_at,
        decided_by=row.decided_by,
        notes=row.notes,
    )


class TicketStore:
    """
    The repository. One instance per process; it holds no state of its own
    beyond the session factory, so it is safe to share between requests.
    """

    def __init__(
        self, sessionmaker: async_sessionmaker[AsyncSession] | None = None
    ) -> None:
        self._sessionmaker = sessionmaker

    @property
    def sessionmaker(self) -> async_sessionmaker[AsyncSession]:
        # Resolved lazily: the engine must not be built at import time, or the
        # tests cannot point it at a temporary database first.
        return self._sessionmaker or get_sessionmaker()

    # ------------------------------------------------------------------ #
    # Tickets
    # ------------------------------------------------------------------ #

    async def replace_all(self, tickets: Iterable[ComplaintTicket]) -> None:
        """
        Replace every ticket. Approvals and replies cascade away with them.

        Only for a genuinely fresh load. The startup path uses `upsert_many`,
        which keeps decisions.
        """
        rows = [_ticket_to_row(t) for t in tickets]
        async with self.sessionmaker.begin() as session:
            await session.execute(delete(TicketRow))
            if rows:
                await session.execute(TicketRow.__table__.insert(), rows)

    async def upsert_many(self, tickets: Iterable[ComplaintTicket]) -> dict[str, int]:
        """
        Load the export without destroying what people have done.

        A ticket already carrying a decided approval keeps its status, route
        reason and category: a human has acted on it, and re-triage must not
        quietly reopen it. Everything else is refreshed from the export, so
        fixing the classifier and restarting does update the untouched tickets.

        Returns a count of what happened, which the startup log reports.
        """
        incoming = list(tickets)
        if not incoming:
            return {"inserted": 0, "refreshed": 0, "preserved": 0}

        async with self.sessionmaker.begin() as session:
            existing_rows = (await session.execute(select(TicketRow))).scalars().all()
            existing = {row.id: row for row in existing_rows}

            decided_ticket_ids = set(
                (
                    await session.execute(
                        select(ApprovalRow.ticket_id).where(ApprovalRow.decided.is_(True))
                    )
                )
                .scalars()
                .all()
            )

            inserted = refreshed = preserved = 0
            new_rows: list[dict[str, Any]] = []

            for ticket in incoming:
                payload = _ticket_to_row(ticket)
                row = existing.get(ticket.id)
                if row is None:
                    new_rows.append(payload)
                    inserted += 1
                    continue

                if ticket.id in decided_ticket_ids:
                    # A person has ruled on this one. Refresh only the fields
                    # that describe the message, never the outcome.
                    for field in ("text", "raw_text", "subject", "customer_name",
                                  "customer_email", "received_at", "order_ref",
                                  "order_value", "currency", "data_issues"):
                        setattr(row, field, payload[field])
                    preserved += 1
                    continue

                for field, value in payload.items():
                    setattr(row, field, value)
                refreshed += 1

            if new_rows:
                await session.execute(TicketRow.__table__.insert(), new_rows)

        return {"inserted": inserted, "refreshed": refreshed, "preserved": preserved}

    async def upsert(self, ticket: ComplaintTicket) -> None:
        payload = _ticket_to_row(ticket)
        async with self.sessionmaker.begin() as session:
            row = await session.get(TicketRow, ticket.id)
            if row is None:
                await session.execute(TicketRow.__table__.insert(), [payload])
            else:
                for field, value in payload.items():
                    setattr(row, field, value)

    async def get_by_external_id(self, external_id: str) -> ComplaintTicket | None:
        """
        The ticket a provider's message already produced, if any.

        This is the idempotency check. A provider that retries must get the
        same answer back, not a second ticket.
        """
        if not external_id:
            return None
        async with self.sessionmaker() as session:
            row = (
                await session.execute(
                    select(TicketRow).where(TicketRow.external_id == external_id)
                )
            ).scalars().first()
            return _row_to_ticket(row) if row else None

    async def get(self, ticket_id: str) -> ComplaintTicket | None:
        async with self.sessionmaker() as session:
            row = await session.get(TicketRow, ticket_id)
            return _row_to_ticket(row) if row else None

    async def all(self) -> list[ComplaintTicket]:
        async with self.sessionmaker() as session:
            rows = (
                await session.execute(select(TicketRow).order_by(TicketRow.source_row))
            ).scalars().all()
            return [_row_to_ticket(r) for r in rows]

    async def count(self) -> int:
        async with self.sessionmaker() as session:
            return int((await session.execute(select(func.count(TicketRow.id)))).scalar_one())

    async def query(
        self,
        *,
        status: TicketStatus | None = None,
        category: IssueCategory | None = None,
        route: RouteDecision | None = None,
        search: str | None = None,
        include_duplicates: bool = True,
        min_severity: float = 0.0,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[ComplaintTicket], int]:
        """
        Filter tickets, returning the page and the total before paging.

        Filtering happens in the database now. The in-memory version pulled all
        2,000 rows into Python and scanned them for every request, which was
        fine at 2,000 and wrong at 200,000.
        """
        conditions = []
        if status is not None:
            conditions.append(TicketRow.status == status.value)
        if category is not None:
            conditions.append(TicketRow.category == category.value)
        if route is not None:
            conditions.append(TicketRow.route == route.value)
        if not include_duplicates:
            conditions.append(TicketRow.duplicate_of.is_(None))
        if min_severity > 0:
            conditions.append(TicketRow.severity >= min_severity)

        needle = (search or "").strip().lower()
        if needle:
            pattern = f"%{needle}%"
            # Matches the fields the in-memory version concatenated and
            # searched, so the behaviour the UI relies on is unchanged.
            conditions.append(
                or_(
                    func.lower(TicketRow.text).like(pattern),
                    func.lower(func.coalesce(TicketRow.subject, "")).like(pattern),
                    func.lower(func.coalesce(TicketRow.customer_name, "")).like(pattern),
                    func.lower(func.coalesce(TicketRow.order_ref, "")).like(pattern),
                    func.lower(func.coalesce(TicketRow.customer_email, "")).like(pattern),
                )
            )

        async with self.sessionmaker() as session:
            total = int(
                (
                    await session.execute(
                        select(func.count(TicketRow.id)).where(*conditions)
                    )
                ).scalar_one()
            )
            rows = (
                await session.execute(
                    select(TicketRow)
                    .where(*conditions)
                    # Worst first: the order a support queue should be worked in.
                    .order_by(TicketRow.severity.desc(), TicketRow.source_row)
                    .limit(limit)
                    .offset(offset)
                )
            ).scalars().all()
        return [_row_to_ticket(r) for r in rows], total

    async def customer_history(
        self, ticket: ComplaintTicket, *, limit: int = 5
    ) -> list[dict[str, Any]]:
        """
        What this customer has contacted us about before.

        Matched on email where there is one and on name otherwise, which is
        the honest limit of this export: it carries no customer ID, so two
        people with the same name and no email would be merged. The agent is
        told the basis for the match so a reviewer can judge it, and nothing
        here can widen what a reply commits -- it only changes the wording.

        Deliberately includes duplicates. A customer chasing the same issue
        three times is the single most useful thing to know before writing to
        them, and dropping repeats would hide exactly that.
        """
        email = (ticket.customer_email or "").strip().lower()
        name = (ticket.customer_name or "").strip().lower()
        if not email and not name:
            return []

        match = (
            func.lower(TicketRow.customer_email) == email
            if email
            else func.lower(TicketRow.customer_name) == name
        )

        async with self.sessionmaker() as session:
            rows = (
                await session.execute(
                    select(TicketRow)
                    .where(match, TicketRow.id != ticket.id)
                    .order_by(TicketRow.received_at.desc().nullslast())
                    .limit(limit)
                )
            ).scalars().all()

        return [
            {
                "ticket_id": r.id,
                "received_at": r.received_at.isoformat() if r.received_at else None,
                "channel": r.channel,
                "category": r.category,
                "order_ref": r.order_ref,
                "status": r.status,
                "same_order": bool(
                    r.order_ref and ticket.order_ref and r.order_ref == ticket.order_ref
                ),
                "summary": (r.text or "")[:140],
            }
            for r in rows
        ]

    # ------------------------------------------------------------------ #
    # Replies
    # ------------------------------------------------------------------ #

    async def record_reply(self, ticket_id: str, body: str) -> None:
        async with self.sessionmaker.begin() as session:
            session.add(ReplyRow(ticket_id=ticket_id, body=body, recorded_at=_now()))

    async def replies_for(self, ticket_id: str) -> list[dict[str, str]]:
        async with self.sessionmaker() as session:
            rows = (
                await session.execute(
                    select(ReplyRow)
                    .where(ReplyRow.ticket_id == ticket_id)
                    .order_by(ReplyRow.recorded_at, ReplyRow.id)
                )
            ).scalars().all()
        return [
            {"body": r.body, "recorded_at": r.recorded_at.isoformat()} for r in rows
        ]

    # ------------------------------------------------------------------ #
    # Approvals
    # ------------------------------------------------------------------ #

    async def seed_approvals_from_tickets(self) -> int:
        """
        Queue an approval for every ticket that needs a person and has none.

        Idempotent: a ticket that already has an approval, decided or not, is
        skipped. That is what makes a restart safe.
        """
        created = 0
        async with self.sessionmaker.begin() as session:
            have = set(
                (await session.execute(select(ApprovalRow.ticket_id))).scalars().all()
            )
            rows = (
                await session.execute(
                    select(TicketRow).where(
                        TicketRow.route.in_([r.value for r in _HUMAN_ROUTES])
                    )
                )
            ).scalars().all()

            for row in rows:
                if row.id in have:
                    continue
                ticket = _row_to_ticket(row)
                approval = ApprovalRequest(
                    thread_id=f"seed-{ticket.id}",
                    ticket_id=ticket.id,
                    action_type=(
                        "send_reply_and_remedy"
                        if ticket.route == RouteDecision.HUMAN_APPROVAL
                        else "review_escalation"
                    ),
                    action_details={
                        "category": ticket.category.value if ticket.category else None,
                        "severity": ticket.severity,
                        "confidence": ticket.classification_confidence,
                        "order_ref": ticket.order_ref,
                        "data_issues": [i.value for i in ticket.data_issues],
                    },
                    reason=ticket.route_reason or "Needs a human decision.",
                    value=ticket.order_value,
                    currency=ticket.currency,
                )
                session.add(ApprovalRow(**_approval_to_row(approval)))
                created += 1
        return created

    async def sync_approval_for(self, ticket: ComplaintTicket, thread_id: str) -> None:
        """Keep the queued approval in step with a re-triaged ticket."""
        async with self.sessionmaker.begin() as session:
            row = (
                await session.execute(
                    select(ApprovalRow).where(ApprovalRow.ticket_id == ticket.id)
                )
            ).scalars().first()

            needs_human = ticket.route in _HUMAN_ROUTES
            if row is not None and row.decided:
                return  # a person has ruled; re-triage does not undo that
            if row is not None and not needs_human:
                await session.delete(row)
                return
            if not needs_human:
                return

            payload = {
                "thread_id": thread_id,
                "action_type": (
                    "send_reply_and_remedy"
                    if ticket.route == RouteDecision.HUMAN_APPROVAL
                    else "review_escalation"
                ),
                "reason": ticket.route_reason or "Needs a human decision.",
                "value": ticket.order_value,
                "currency": ticket.currency,
                "action_details": {
                    "category": ticket.category.value if ticket.category else None,
                    "severity": ticket.severity,
                    "confidence": ticket.classification_confidence,
                    "order_ref": ticket.order_ref,
                    "data_issues": [i.value for i in ticket.data_issues],
                },
            }
            if row is None:
                approval = ApprovalRequest(ticket_id=ticket.id, **payload)
                session.add(ApprovalRow(**_approval_to_row(approval)))
            else:
                for field, value in payload.items():
                    setattr(row, field, value)

    async def approval_for_ticket(self, ticket_id: str) -> ApprovalRequest | None:
        """
        The queue entry for a ticket, if it has one.

        How the chat proves an escalation happened before saying so: the
        reference it gives the customer is the id of a row that exists.
        """
        async with self.sessionmaker() as session:
            row = (
                await session.execute(
                    select(ApprovalRow).where(ApprovalRow.ticket_id == ticket_id)
                )
            ).scalars().first()
            return _row_to_approval(row) if row is not None else None

    async def get_approval(self, request_id: str) -> ApprovalRequest | None:
        async with self.sessionmaker() as session:
            row = await session.get(ApprovalRow, request_id)
            return _row_to_approval(row) if row else None

    async def query_approvals(
        self, *, pending_only: bool = True, limit: int = 50, offset: int = 0
    ) -> tuple[list[ApprovalRequest], int]:
        conditions = [ApprovalRow.decided.is_(False)] if pending_only else []
        async with self.sessionmaker() as session:
            total = int(
                (
                    await session.execute(
                        select(func.count(ApprovalRow.request_id)).where(*conditions)
                    )
                ).scalar_one()
            )
            rows = (
                await session.execute(
                    select(ApprovalRow)
                    .where(*conditions)
                    # Highest value first: that is where the money and the risk are.
                    .order_by(ApprovalRow.value.desc().nullslast(), ApprovalRow.created_at)
                    .limit(limit)
                    .offset(offset)
                )
            ).scalars().all()
        return [_row_to_approval(r) for r in rows], total

    async def decide_approval(
        self,
        request_id: str,
        *,
        approved: bool,
        decided_by: str,
        notes: str | None,
        edited_reply: str | None,
        decided_by_role: str | None = None,
    ) -> ApprovalRequest:
        """
        Record a decision, apply its effect to the ticket, and write the audit
        entry — all in one transaction.

        One transaction matters three times over. A decision recorded while
        the ticket stayed in the queue, a ticket marked resolved with no
        decision behind it, and an approved refund with no record of who
        approved it are all states a support lead would have to untangle by
        hand. None of them is reachable now: the three writes commit together
        or not at all.

        `decided_by_role` is optional only so the store stays usable from a
        test that does not care about auditing. The API always supplies it.
        """
        async with self.sessionmaker.begin() as session:
            row = await session.get(ApprovalRow, request_id)
            if row is None:
                raise KeyError(request_id)

            row.decided = True
            row.approved = approved
            row.decided_at = _now()
            row.decided_by = decided_by
            row.notes = notes

            if edited_reply and row.draft:
                draft = dict(row.draft)
                draft["body"] = edited_reply
                draft["generated_by"] = "human_edited"
                row.draft = draft

            ticket_row = await session.get(TicketRow, row.ticket_id)
            if ticket_row is not None:
                if approved:
                    ticket_row.status = TicketStatus.AUTO_RESOLVED.value
                    ticket_row.route_reason = (
                        f"{ticket_row.route_reason} Approved by {decided_by}."
                        if ticket_row.route_reason
                        else f"Approved by {decided_by}."
                    )
                    body = edited_reply or (
                        row.draft.get("body") if row.draft else None
                    )
                    if body:
                        session.add(
                            ReplyRow(
                                ticket_id=ticket_row.id, body=body, recorded_at=_now()
                            )
                        )
                else:
                    ticket_row.status = TicketStatus.ESCALATED.value

            if decided_by_role is not None:
                AuditLog.record_in_session(
                    session,
                    action="approval.decided",
                    actor=decided_by,
                    actor_role=decided_by_role,
                    ticket_id=row.ticket_id,
                    request_id_ref=request_id,
                    approved=approved,
                    value=row.value,
                    currency=row.currency,
                    action_type=row.action_type,
                    # "Approved as drafted" and "approved after rewriting the
                    # reply" are different events, and a run of the second is
                    # the clearest signal that the drafting is wrong.
                    draft_edited=bool(edited_reply),
                    notes=notes,
                )

            return _row_to_approval(row)

    # ------------------------------------------------------------------ #
    # Aggregates
    # ------------------------------------------------------------------ #

    async def set_batch_result(self, result: BatchTriageResult) -> None:
        """Store the latest run and drop the previous one; only the last is read."""
        async with self.sessionmaker.begin() as session:
            await session.execute(delete(BatchResultRow))
            session.add(BatchResultRow(payload=result.model_dump(mode="json")))

    async def batch_result(self) -> BatchTriageResult | None:
        async with self.sessionmaker() as session:
            row = (
                await session.execute(
                    select(BatchResultRow).order_by(BatchResultRow.created_at.desc()).limit(1)
                )
            ).scalars().first()
        return BatchTriageResult(**row.payload) if row else None

    async def overview(self) -> TriageOverview:
        """
        The dashboard's headline figures.

        Counted with GROUP BY rather than by loading every ticket and counting
        in Python, which is the difference between one small query and 2,000
        rows crossing the wire for a four-number summary.
        """
        async with self.sessionmaker() as session:
            total = int(
                (await session.execute(select(func.count(TicketRow.id)))).scalar_one()
            )

            category_rows = (
                await session.execute(
                    select(TicketRow.category, func.count()).group_by(TicketRow.category)
                )
            ).all()
            status_rows = (
                await session.execute(
                    select(TicketRow.status, func.count()).group_by(TicketRow.status)
                )
            ).all()
            route_rows = (
                await session.execute(
                    select(TicketRow.route, func.count()).group_by(TicketRow.route)
                )
            ).all()
            mean_severity = (
                await session.execute(select(func.avg(TicketRow.severity)))
            ).scalar()

        categories = Counter({(c or "unclassified"): n for c, n in category_rows})
        statuses = Counter({s: n for s, n in status_rows})
        routes = Counter({r: n for r, n in route_rows if r})

        batch = await self.batch_result()
        quality: DataQualityReport | None = batch.data_quality if batch else None

        return TriageOverview(
            total_tickets=total,
            category_breakdown=dict(categories.most_common()),
            status_breakdown=dict(statuses.most_common()),
            route_breakdown=dict(routes.most_common()),
            auto_resolvable=routes.get(RouteDecision.AUTO_REPLY.value, 0),
            needs_approval=routes.get(RouteDecision.HUMAN_APPROVAL.value, 0),
            escalated=routes.get(RouteDecision.HUMAN_ESCALATION.value, 0),
            no_action=routes.get(RouteDecision.NO_ACTION.value, 0),
            mean_severity=round(float(mean_severity), 4) if mean_severity is not None else 0.0,
            unclassified=categories.get(IssueCategory.UNCLASSIFIED.value, 0),
            data_quality=quality,
        )
