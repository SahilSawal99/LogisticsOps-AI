"""
The database schema.

Three things live here and they have different lifetimes, which is the whole
reason this file exists:

  tickets    derived. Re-ingested and re-triaged from the export on every
             start, deterministically, so losing them costs nothing.
  approvals  **not** derived. A person looked at a refund and made a call.
             Losing that is losing the only record of a human decision.
  replies    not derived either: what was actually said to a customer.

The previous in-memory store treated all three the same and lost all three on
restart. The startup path in `main.py` now reloads tickets and *preserves*
decisions, so a deploy in the middle of a shift does not silently reopen
everything the team has already worked.

Portability: JSON columns are `JSONB` on PostgreSQL and plain `JSON` on SQLite,
so the test suite runs on SQLite in milliseconds while production runs on
Postgres. Enums are stored as strings rather than native database enums,
because adding a category should be a code change and a migration of data, not
an `ALTER TYPE` that locks the table.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import JSON

# JSONB where it exists, JSON where it does not.
JSONType = JSON().with_variant(JSONB(), "postgresql")


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class TicketRow(Base):
    """One normalised complaint."""

    __tablename__ = "tickets"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    source_row: Mapped[int] = mapped_column(Integer, default=0)
    channel: Mapped[str] = mapped_column(String(32), default="unknown")

    customer_name: Mapped[str | None] = mapped_column(String(200))
    customer_email: Mapped[str | None] = mapped_column(String(320))
    subject: Mapped[str | None] = mapped_column(String(500))
    text: Mapped[str] = mapped_column(Text, default="")
    raw_text: Mapped[str] = mapped_column(Text, default="")
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    order_ref: Mapped[str | None] = mapped_column(String(64), index=True)
    order_value: Mapped[float | None] = mapped_column(Float)
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    value_source: Mapped[str] = mapped_column(String(32), default="unknown")
    language: Mapped[str] = mapped_column(String(8), default="en")

    category: Mapped[str | None] = mapped_column(String(32))
    secondary_categories: Mapped[list[str]] = mapped_column(JSONType, default=list)
    classification_confidence: Mapped[float] = mapped_column(Float, default=0.0)
    severity: Mapped[float] = mapped_column(Float, default=0.0)
    severity_drivers: Mapped[list[str]] = mapped_column(JSONType, default=list)

    status: Mapped[str] = mapped_column(String(32), default="new")
    route: Mapped[str | None] = mapped_column(String(32))
    route_reason: Mapped[str | None] = mapped_column(Text)

    data_issues: Mapped[list[str]] = mapped_column(JSONType, default=list)
    dedupe_key: Mapped[str] = mapped_column(String(64), default="", index=True)
    # The provider's own id for the message this ticket came from, unique so
    # the database refuses a second copy. Providers retry on timeout or on a
    # 5xx, often several times, and without this one complaint becomes three
    # tickets. Null for everything loaded from the export.
    external_id: Mapped[str | None] = mapped_column(String(128), unique=True)
    duplicate_of: Mapped[str | None] = mapped_column(String(64))
    ticket_metadata: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)

    replies: Mapped[list["ReplyRow"]] = relationship(
        back_populates="ticket", cascade="all, delete-orphan", lazy="selectin"
    )

    __table_args__ = (
        # The queue is worked worst-first, so this is the ordering of almost
        # every read the UI performs.
        Index("ix_tickets_severity_row", severity.desc(), source_row),
        Index("ix_tickets_status", status),
        Index("ix_tickets_category", category),
        Index("ix_tickets_route", route),
    )


class ApprovalRow(Base):
    """A decision a person was asked to make, and what they decided."""

    __tablename__ = "approvals"

    request_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    thread_id: Mapped[str] = mapped_column(String(64), default="")
    ticket_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tickets.id", ondelete="CASCADE"), index=True
    )
    action_type: Mapped[str] = mapped_column(String(64), default="")
    action_details: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    reason: Mapped[str] = mapped_column(Text, default="")
    value: Mapped[float | None] = mapped_column(Float)
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    draft: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    decided: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    approved: Mapped[bool | None] = mapped_column(Boolean)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_by: Mapped[str | None] = mapped_column(String(200))
    notes: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        # The queue is shown highest-value-first: that is where the money and
        # the risk are.
        Index("ix_approvals_pending_value", decided, value.desc()),
    )


class ReplyRow(Base):
    """What was actually said to a customer, and when it was recorded."""

    __tablename__ = "replies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ticket_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tickets.id", ondelete="CASCADE"), index=True
    )
    body: Mapped[str] = mapped_column(Text)
    recorded_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    ticket: Mapped[TicketRow] = relationship(back_populates="replies")


class AuditEventRow(Base):
    """
    One recorded decision.

    This was an append-only JSONL file, which was the right floor when there
    was no database. Moving it into a table buys the property the file could
    not have: **the audit record is written in the same transaction as the
    decision it describes.** With the file, the decision committed and the
    record was appended separately, so a crash between the two left an
    approved refund with nothing saying who approved it. Now either both land
    or neither does.

    Append-only is a convention here, not a guarantee -- a table row can be
    updated or deleted, and a file is harder to rewrite convincingly. Where
    that matters, revoke UPDATE and DELETE on this table from the application's
    database role; the application only ever inserts and selects, so nothing
    breaks:

        REVOKE UPDATE, DELETE ON audit_events FROM triage;
    """

    __tablename__ = "audit_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, index=True)
    action: Mapped[str] = mapped_column(String(64), index=True)
    actor: Mapped[str] = mapped_column(String(200), index=True)
    actor_role: Mapped[str] = mapped_column(String(32))
    outcome: Mapped[str] = mapped_column(String(32), default="ok")
    # The correlation ID of the request that caused this, so an audit entry
    # can be joined to the log lines behind it.
    request_id: Mapped[str | None] = mapped_column(String(64), index=True)
    ticket_id: Mapped[str | None] = mapped_column(String(64), index=True)
    # Everything action-specific: the money committed, whether the draft was
    # edited, the notes. Kept as a document because the fields differ per
    # action and normalising them would mean a migration per new action.
    detail: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)

    __table_args__ = (
        Index("ix_audit_at_desc", at.desc()),
    )


class ConversationRow(Base):
    """
    One customer's thread. Created on the first message and kept.

    The ticket asks for context across messages, which needs somewhere to
    keep it. Identity fields live here rather than on each turn because they
    are a property of the person, and because Phase 3's ownership check needs
    one place to ask "has this conversation been verified?".
    """

    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, index=True
    )

    # What the customer has told us. Claimed, not proven: `ownership_verified`
    # is the only field that means anything has been checked.
    order_ref: Mapped[str | None] = mapped_column(String(64), index=True)
    email: Mapped[str | None] = mapped_column(String(320))
    phone: Mapped[str | None] = mapped_column(String(40))
    ownership_verified: Mapped[bool] = mapped_column(Boolean, default=False)

    message_count: Mapped[int] = mapped_column(Integer, default=0)


class ChatMessageRow(Base):
    """
    One turn. Both sides are stored: replaying only the customer's half would
    lose what the agent already told them, and the agent would repeat itself.
    """

    __tablename__ = "chat_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("conversations.id", ondelete="CASCADE"), index=True
    )
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    role: Mapped[str] = mapped_column(String(16))          # "customer" | "agent"
    content: Mapped[str] = mapped_column(Text)

    # Only on an agent turn: what was decided and why, so a thread can be
    # audited without re-running anything.
    decision: Mapped[str | None] = mapped_column(String(32))
    risk_level: Mapped[str | None] = mapped_column(String(16))
    ticket_id: Mapped[str | None] = mapped_column(String(64))

    # What wrote the reply, stored alongside it. Without this a stored
    # transcript cannot distinguish a model answer from a deterministic
    # template -- and when the provider ran out of credit, every reply became
    # a template while still reading like a model wrote it. A report counting
    # "AI-resolved" conversations over such a transcript would be wrong and
    # would have no way to know.
    #
    # `answer_source_detail` is the *internal* reason, for operators: it may
    # contain a raw provider error, so it is never the string sent to a
    # customer. `chat.py:_safe_reason` builds that one separately.
    answer_source: Mapped[str | None] = mapped_column(String(32))
    answer_source_detail: Mapped[str | None] = mapped_column(Text)
    model: Mapped[str | None] = mapped_column(String(128))

    __table_args__ = (
        Index("ix_chat_messages_conv_at", conversation_id, at),
    )


class BatchResultRow(Base):
    """
    The most recent whole-export triage run, stored whole.

    Kept as a JSON document rather than normalised into columns: it is a report
    that is written once and read as a unit, never queried by field, and
    normalising it would mean a migration every time a figure is added to it.
    """

    __tablename__ = "batch_results"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONType)
