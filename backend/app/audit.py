"""
The audit trail for decisions that affect a customer.

`decided_by` was once a free-text field on the request body defaulting to
`"unknown"`. It recorded whatever the caller typed, which is not an audit trail
— it is a suggestion. The actor comes from the authenticated principal and the
client cannot influence it.

What is recorded, and why these:

  who      the authenticated operator, never a client-supplied string
  what     the action, and the identifiers needed to find the ticket again
  when     UTC, to the millisecond
  which    the request ID, so the entry joins to the log lines behind it
  effect   for an approval: the decision, the money it commits, and whether
           the operator edited the draft before sending it

The last one matters more than it looks. "Approved as drafted" and "approved
after rewriting the reply" are different events: a run of the second is the
clearest signal available that the drafting is wrong, and without recording it
there is no way to see the pattern.

**Storage moved from an append-only file into the database**, which buys the
one property the file could not have. With the file, the decision committed
and the record was appended afterwards; a crash in between left an approved
refund with nothing saying who approved it. `record_in_session` writes the
entry inside the caller's transaction, so the decision and the evidence for it
land together or not at all.

Append-only is now a convention rather than a property of the medium. Where
that matters, take UPDATE and DELETE away from the application's database role
— see the note on `AuditEventRow`.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from .db import get_sessionmaker
from .db_models import AuditEventRow
from .logging_config import request_id_var

logger = logging.getLogger(__name__)


def _event(
    *,
    action: str,
    actor: str,
    actor_role: str,
    outcome: str,
    ticket_id: str | None,
    detail: dict[str, Any],
) -> AuditEventRow:
    return AuditEventRow(
        at=datetime.now(timezone.utc),
        action=action,
        actor=actor,
        actor_role=actor_role,
        outcome=outcome,
        request_id=request_id_var.get(),
        ticket_id=ticket_id,
        detail=detail,
    )


class AuditLog:
    """
    Reads and writes the decision trail.

    Holds no state beyond the session factory, so one instance per process is
    fine and it is safe to share between requests.
    """

    def __init__(
        self, sessionmaker: async_sessionmaker[AsyncSession] | None = None
    ) -> None:
        self._sessionmaker = sessionmaker

    @property
    def sessionmaker(self) -> async_sessionmaker[AsyncSession]:
        # Resolved lazily so the engine is not built at import time; the tests
        # have to point it at a temporary database first.
        return self._sessionmaker or get_sessionmaker()

    @staticmethod
    def record_in_session(
        session: AsyncSession,
        *,
        action: str,
        actor: str,
        actor_role: str,
        outcome: str = "ok",
        ticket_id: str | None = None,
        **detail: Any,
    ) -> None:
        """
        Add an entry to a transaction the caller already has open.

        **The preferred way to record anything that changes state.** The entry
        commits with the change it describes, so the two cannot disagree.
        """
        session.add(
            _event(
                action=action, actor=actor, actor_role=actor_role,
                outcome=outcome, ticket_id=ticket_id, detail=detail,
            )
        )

    async def record(
        self,
        *,
        action: str,
        actor: str,
        actor_role: str,
        outcome: str = "ok",
        ticket_id: str | None = None,
        **detail: Any,
    ) -> dict[str, Any]:
        """
        Record an entry in a transaction of its own.

        For actions with no surrounding transaction to join. A failure is
        raised rather than swallowed: an action whose audit entry could not be
        written must not be reported to the caller as having succeeded.
        """
        row = _event(
            action=action, actor=actor, actor_role=actor_role,
            outcome=outcome, ticket_id=ticket_id, detail=detail,
        )
        try:
            async with self.sessionmaker.begin() as session:
                session.add(row)
        except Exception as exc:  # noqa: BLE001 - logged loudly, then re-raised
            logger.error(
                "AUDIT WRITE FAILED for %s by %s: %s. The event exists in this "
                "log line only.", action, actor, exc,
            )
            raise
        return self._as_dict(row)

    async def tail(self, limit: int = 100) -> list[dict[str, Any]]:
        """The most recent entries, newest first."""
        async with self.sessionmaker() as session:
            rows = (
                await session.execute(
                    select(AuditEventRow)
                    .order_by(AuditEventRow.at.desc(), AuditEventRow.id.desc())
                    .limit(limit)
                )
            ).scalars().all()
        return [self._as_dict(r) for r in rows]

    async def for_ticket(self, ticket_id: str, limit: int = 50) -> list[dict[str, Any]]:
        """Everything recorded against one ticket, newest first."""
        async with self.sessionmaker() as session:
            rows = (
                await session.execute(
                    select(AuditEventRow)
                    .where(AuditEventRow.ticket_id == ticket_id)
                    .order_by(AuditEventRow.at.desc(), AuditEventRow.id.desc())
                    .limit(limit)
                )
            ).scalars().all()
        return [self._as_dict(r) for r in rows]

    async def stats(self) -> dict[str, Any]:
        async with self.sessionmaker() as session:
            total = int(
                (await session.execute(select(func.count(AuditEventRow.id)))).scalar_one()
            )
            by_action = (
                await session.execute(
                    select(AuditEventRow.action, func.count())
                    .group_by(AuditEventRow.action)
                )
            ).all()
            newest = (
                await session.execute(select(func.max(AuditEventRow.at)))
            ).scalar()
        return {
            "events": total,
            "by_action": {action: count for action, count in by_action},
            "newest": newest.isoformat() if newest else None,
        }

    @staticmethod
    def _as_dict(row: AuditEventRow) -> dict[str, Any]:
        return {
            "at": row.at.isoformat(timespec="milliseconds") if row.at else None,
            "action": row.action,
            "actor": row.actor,
            "actor_role": row.actor_role,
            "outcome": row.outcome,
            "request_id": row.request_id,
            "ticket_id": row.ticket_id,
            **(row.detail or {}),
        }
