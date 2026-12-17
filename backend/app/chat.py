"""
The customer-facing chat, and the one place a query becomes an answer.

LOG-001's core rule is that every statement reaching a customer comes from
retrieved data, approved policy, a confirmed action, or an honest "I don't
know". This module is where that is enforced for a conversational query, and
it does it by **reusing the triage pipeline rather than running beside it**.

A chat message is a complaint. So it is normalised by `ingest.row_to_ticket`
— the same order-reference extraction, encoding repair, defect flags and
prompt-injection check as a row from the export — then classified, routed and
drafted by the same agent. A second implementation would be a second set of
guardrails to keep in step, and the one that drifted would be the one talking
to customers.

What this module adds on top:

  conversation state   turns persisted, context replayed within a bound
  the decision         `answered`, `escalated`, `needs_more_info`,
                       `unavailable` — derived from the route and the
                       evidence, never from the model
  provenance           every fact's source and retrieval time, carried out
  honesty about doing  `action_status` says what was actually recorded, and
                       the only "sent" this system can claim is "not sent"

**Nothing the browser sends can change how the agent behaves.** There is no
field for a system prompt, a role, a model or a temperature; the request
model has no place to put one. A message that *looks* like an instruction is
complaint text, and `injection.py` flags it, which routes it to a person.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select

from .agent import TriageAgent
from .config import Settings
from .db import get_sessionmaker
from .db_models import ChatMessageRow, ConversationRow
from .formatting import normalise_reply
from .ingest import row_to_ticket
from .schemas import (
    ActionStatus,
    AgentResponse,
    AnswerSource,
    ChatDecision,
    ChatRequest,
    ChatResponse,
    ComplaintTicket,
    DataIssue,
    IssueCategory,
    RiskLevel,
    RouteDecision,
    Source,
)

logger = logging.getLogger(__name__)


# Customer-facing text for each reason a template wrote the reply, keyed by a
# marker in the internal reason.
#
# **The internal reason is never echoed to a customer.** It is written for an
# operator and can contain a raw provider response: `drafting.py` builds
# `f"model unavailable: {exc}"`, and that exception carries up to 300
# characters of OpenRouter's own JSON -- an account id, a billing URL, a
# key fragment. Passing it through would put a provider error, and possibly a
# secret, in the chat window. The detailed reason is still kept, on the trace
# and in the audit record, where it belongs.
#
# Order matters: the first marker found wins, so the specific markers come
# before the general ones.
_TEMPLATE_REASONS: tuple[tuple[str, str], ...] = (
    ("no model drafting for this category",
     "this kind of message is answered by a person, so no reply was drafted"),
    ("guardrails rejected",
     "a drafted reply did not hold up against the evidence, so a standard "
     "reply was used instead"),
    ("cut off at the token limit",
     "a drafted reply was incomplete, so a standard reply was used instead"),
    ("budget",
     "automatic drafting is paused, so a standard reply was used"),
    ("model unavailable",
     "automatic drafting was unavailable, so a standard reply was used"),
    ("no api key",
     "automatic drafting is switched off, so a standard reply was used"),
    ("model drafting is off",
     "automatic drafting is switched off, so a standard reply was used"),
)

_GENERIC_TEMPLATE_REASON = "a standard reply was used rather than a drafted one"


def _safe_reason(provenance: dict[str, Any]) -> str:
    """
    One of a fixed set of phrases. Never a string a provider chose.

    An unrecognised internal reason falls through to the generic phrase rather
    than being shown, so adding a new reason in `drafting.py` can never leak
    one by default -- the failure mode is a vaguer message, not a disclosure.
    """
    internal = str(provenance.get("reason") or "").lower()
    for marker, safe in _TEMPLATE_REASONS:
        if marker in internal:
            return safe
    return _GENERIC_TEMPLATE_REASON


@dataclass
class ConversationState:
    """
    A conversation's values, detached from the session that read them.

    Carried as plain data rather than an ORM row so nothing later in the turn
    touches a closed session, and so the transaction commits as soon as it is
    done.
    """

    id: str
    order_ref: str | None
    email: str | None
    phone: str | None
    ownership_verified: bool
    message_count: int


def _now() -> datetime:
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------- #
# Risk
# --------------------------------------------------------------------------- #
# Deterministic, from the route and the severity the rules produced. The model
# never sets this and cannot lower it. Phase 3 widens the categories; the
# property that matters is already here.

def risk_from(ticket: ComplaintTicket) -> RiskLevel:
    drivers = set(ticket.severity_drivers)
    if {"safety or injury", "legal or chargeback threat"} & drivers:
        return RiskLevel.CRITICAL
    if DataIssue.POSSIBLE_PROMPT_INJECTION in ticket.data_issues:
        return RiskLevel.CRITICAL
    if ticket.route == RouteDecision.HUMAN_ESCALATION or ticket.severity >= 0.8:
        return RiskLevel.HIGH
    if ticket.route == RouteDecision.HUMAN_APPROVAL or ticket.severity >= 0.4:
        return RiskLevel.MEDIUM
    return RiskLevel.LOW


# --------------------------------------------------------------------------- #
# What is still missing from the customer
# --------------------------------------------------------------------------- #

def missing_information(ticket: ComplaintTicket, verified: bool) -> list[str]:
    """
    What the agent would need to go further, in words a customer can act on.

    Only things *they* can supply. "The order system is unreachable" is not
    missing information, it is `unavailable`, and telling someone to fix it
    would be rude as well as useless.
    """
    missing: list[str] = []
    if ticket.order_ref is None:
        missing.append("your order number")
    if not verified and ticket.order_ref is not None:
        missing.append(
            "the email address or phone number on the order, so we can check "
            "it belongs to you"
        )
    if ticket.category in (None, IssueCategory.UNCLASSIFIED) and ticket.text.strip():
        missing.append("a little more about what went wrong")
    return missing


# --------------------------------------------------------------------------- #
# The service
# --------------------------------------------------------------------------- #


class ChatService:
    def __init__(self, agent: TriageAgent, settings: Settings) -> None:
        self._agent = agent
        self._settings = settings

    @property
    def _sessionmaker(self):
        return get_sessionmaker()

    # -- conversation ------------------------------------------------------ #

    async def _load_or_create(self, request: ChatRequest) -> ConversationState:
        """
        Fetch the conversation, or start one.

        An id the caller supplies that does not exist starts a fresh
        conversation under a **new** id rather than that one. Honouring an
        arbitrary id would let a caller write into a thread by guessing it.
        """
        async with self._sessionmaker.begin() as session:
            row = None
            if request.conversation_id:
                row = await session.get(ConversationRow, request.conversation_id)

            if row is None:
                row = ConversationRow(
                    id=f"conv_{uuid.uuid4().hex[:20]}",
                    created_at=_now(),
                    last_seen_at=_now(),
                )
                session.add(row)

            # Details the customer offers accumulate on the thread, so they do
            # not have to repeat them. Claimed, never proven: only
            # `ownership_verified` means anything was checked, and Phase 3
            # owns that.
            if request.order_ref:
                row.order_ref = request.order_ref.strip()
            if request.email:
                row.email = request.email.strip().lower()
            if request.phone:
                row.phone = request.phone.strip()

            row.last_seen_at = _now()
            row.message_count = (row.message_count or 0) + 1

            # Flush so the row exists before anything references it, then
            # carry plain values out. The first version expunged the row
            # inside the transaction, which detached it before the INSERT and
            # silently discarded every new conversation: each turn started a
            # fresh thread and no history was ever kept.
            await session.flush()
            return ConversationState(
                id=row.id,
                order_ref=row.order_ref,
                email=row.email,
                phone=row.phone,
                ownership_verified=bool(row.ownership_verified),
                message_count=row.message_count,
            )

    async def _history(self, conversation_id: str) -> list[ChatMessageRow]:
        """The last few turns, oldest first. Bounded: a thread has no end."""
        limit = max(1, self._settings.chat_history_turns) * 2
        async with self._sessionmaker() as session:
            rows = (
                await session.execute(
                    select(ChatMessageRow)
                    .where(ChatMessageRow.conversation_id == conversation_id)
                    .order_by(ChatMessageRow.at.desc(), ChatMessageRow.id.desc())
                    .limit(limit)
                )
            ).scalars().all()
        return list(reversed(rows))

    async def _record(
        self, conversation_id: str, role: str, content: str, **extra: Any
    ) -> None:
        async with self._sessionmaker.begin() as session:
            session.add(
                ChatMessageRow(
                    conversation_id=conversation_id,
                    at=_now(),
                    role=role,
                    content=content[: self._settings.chat_max_message_chars],
                    **extra,
                )
            )

    # -- the turn ---------------------------------------------------------- #

    async def answer(self, request: ChatRequest) -> ChatResponse:
        """
        One customer turn, end to end.

        Never raises for an expected failure. A provider that is down, a model
        that is unreachable and a case that could not be created are all
        answers with a decision, not exceptions — the customer is owed a reply
        either way.
        """
        conversation = await self._load_or_create(request)
        await self._record(conversation.id, "customer", request.message)

        history = await self._history(conversation.id)

        # The same normalisation as an export row. A chat message gets the
        # order-reference extraction, the defect flags and the injection check
        # that a complaint from the CSV gets, because it is one.
        ticket = row_to_ticket(
            {
                "complaint_id": f"chat_{uuid.uuid4().hex[:16]}",
                "received_at": _now().isoformat(),
                "channel": "chat",
                "customer_name": "",
                "customer_email": conversation.email or "",
                "subject": "",
                "body": request.message,
                "order_ref": conversation.order_ref or "",
                "order_value": "",
            },
            0,
        )
        ticket.metadata = {
            **(ticket.metadata or {}),
            "source": "chat",
            "conversation_id": conversation.id,
            "turn": conversation.message_count,
        }

        try:
            response, triaged = await self._agent.triage_ticket(
                ticket, f"chat-{conversation.id}"
            )
        except Exception:  # noqa: BLE001 - the customer still gets a reply
            logger.exception("Chat triage failed for %s", conversation.id)
            return await self._unavailable(
                conversation.id,
                "Something went wrong on our side while looking into this. "
                "Nothing has been changed on your order. Please try again, or "
                "reply and a colleague will pick it up.",
            )

        verified = bool(conversation.ownership_verified)
        risk = risk_from(triaged)
        missing = missing_information(triaged, verified)
        evidence = response.evidence or {}
        sources = self._sources(evidence, triaged)

        decision, action_status = self._decide(triaged, evidence, missing)

        answer = (
            response.draft.body
            if response.draft is not None
            else self._fallback_answer(decision, missing)
        )

        source, source_reason, model = self._attribute(
            response, decision, has_draft=response.draft is not None
        )

        # If we are waiting on the customer, the answer has to say so.
        #
        # Whether a drafted reply happens to ask for the order number was left
        # to the draft, so the same situation produced an answer that asked
        # and one that did not. `needs_more_information` was correct either
        # way, but a customer reads the prose, not the field.
        if decision == ChatDecision.NEEDS_MORE_INFO and missing:
            answer = self._ensure_ask(answer, missing)

        # Formatting is the last thing done to the text, and it is deliberately
        # last. The evidence validator in `drafting.py` has already run against
        # the model's raw words; normalising first would mean checking one
        # string and sending another. `normalise_reply` only moves markers
        # around — it cannot introduce a claim, so running it after the check
        # does not put anything past the check.
        answer = normalise_reply(answer)

        # An escalation is reported only when something persistent exists to
        # point at. Phase 3 creates real cases; until then the approval queue
        # is the record, and `escalation` stays None rather than naming a
        # reference that does not exist.
        escalation = None

        await self._record(
            conversation.id, "agent", answer,
            decision=decision.value, risk_level=risk.value, ticket_id=triaged.id,
            answer_source=source.value,
            # The internal reason here, not the customer-facing one: an
            # operator auditing this thread needs the provider's actual
            # complaint, and the record is not shown to customers.
            answer_source_detail=(response.draft_provenance or {}).get("reason"),
            model=model,
        )

        return ChatResponse(
            conversation_id=conversation.id,
            answer=answer,
            decision=decision,
            risk_level=risk,
            sources=sources,
            retrieved_at=_now(),
            escalation=escalation,
            needs_more_information=missing,
            action_status=action_status,
            answer_source=source,
            answer_source_reason=source_reason,
            model=model,
            ticket_id=triaged.id,
        )

    # -- attribution ------------------------------------------------------ #

    @staticmethod
    def _attribute(
        response: AgentResponse,
        decision: ChatDecision,
        *,
        has_draft: bool,
    ) -> tuple[AnswerSource, str | None, str | None]:
        """
        What wrote this answer, in the customer's own response.

        The order of these checks is the point. `unavailable` and `escalated`
        are *about* the answer rather than about who wrote it, and they are
        decided first, because saying "a live model wrote it" of a reply whose
        only content is "a colleague will be in touch" is true and useless.

        Everything else reads the drafting provenance. A template is never
        reported as a model reply -- on the day this was written the provider
        was out of credit and every reply came from the template, which is
        exactly the condition that makes an unlabelled answer misleading.
        """
        if decision == ChatDecision.UNAVAILABLE:
            return (
                AnswerSource.INTEGRATION_UNAVAILABLE,
                "a provider this answer depended on could not be reached",
                None,
            )
        if decision == ChatDecision.ESCALATED:
            return (
                AnswerSource.HUMAN_ESCALATION,
                "handed to a person; the reply says so and claims nothing else",
                None,
            )

        provenance = response.draft_provenance or {}

        if not has_draft:
            return (
                AnswerSource.DETERMINISTIC,
                "no draft was produced; the reply is a fixed response",
                None,
            )

        if provenance.get("generated_by") == "llm":
            return (
                AnswerSource.LIVE_MODEL,
                "written by the model and checked against the evidence",
                provenance.get("model") or None,
            )

        return AnswerSource.DETERMINISTIC, _safe_reason(provenance), None

    # -- decision ---------------------------------------------------------- #

    def _decide(
        self,
        ticket: ComplaintTicket,
        evidence: dict[str, Any],
        missing: list[str],
    ) -> tuple[ChatDecision, ActionStatus]:
        """
        What happened to this query, from the route and the evidence.

        Order matters. `unavailable` is checked first because a provider being
        down is not the customer's problem to solve and must not be dressed up
        as a request for more information.
        """
        order = evidence.get("order_status") or {}
        if order.get("unavailable"):
            return ChatDecision.UNAVAILABLE, ActionStatus.NONE

        # An escalation is always an escalation: safety, legal, abuse and
        # injection reach a person whatever else is true, and asking that
        # customer for more details would be both wrong and insulting.
        if ticket.route == RouteDecision.HUMAN_ESCALATION:
            return ChatDecision.ESCALATED, ActionStatus.ESCALATED

        # An approval held up only by something the customer can supply is
        # reported as needing that, not as escalated. Both are true; only one
        # is actionable for them, and "a colleague will be in touch" when we
        # are simply waiting on an order number is the worse answer.
        if ticket.route == RouteDecision.HUMAN_APPROVAL:
            if missing:
                return ChatDecision.NEEDS_MORE_INFO, ActionStatus.NONE
            return ChatDecision.ESCALATED, ActionStatus.ESCALATED

        if missing:
            return ChatDecision.NEEDS_MORE_INFO, ActionStatus.NONE

        if ticket.route == RouteDecision.AUTO_REPLY:
            # The only "done" this system can honestly claim: the reply is
            # recorded against the ticket, and no mail provider exists.
            return ChatDecision.ANSWERED, ActionStatus.RECORDED_NOT_SENT

        return ChatDecision.ANSWERED, ActionStatus.NONE

    def _sources(
        self, evidence: dict[str, Any], ticket: ComplaintTicket
    ) -> list[Source]:
        """Every fact the answer could have rested on, with where it came from."""
        now = _now()
        sources: list[Source] = []

        order = evidence.get("order_status") or {}
        if order:
            sources.append(
                Source(
                    kind="order_lookup",
                    id=order.get("order_ref") or ticket.order_ref,
                    detail=(
                        f"status {order.get('status')}" if order.get("found")
                        else "not found"
                    ),
                    retrieved_at=now,
                    source=str(order.get("source", "unknown")),
                )
            )

        policy = evidence.get("policy") or {}
        for clause in policy.get("results", []):
            sources.append(
                Source(
                    kind="policy",
                    id=clause.get("id"),
                    detail=(clause.get("text") or "")[:160],
                    retrieved_at=now,
                    source=str(policy.get("source", "unknown")),
                )
            )

        return sources

    def _fallback_answer(self, decision: ChatDecision, missing: list[str]) -> str:
        """
        What to say when no draft was produced.

        Plain, specific, and free of any claim about what was done. The
        wording asks for exactly what is missing rather than "more details",
        which is a request a customer cannot act on.
        """
        if decision == ChatDecision.NEEDS_MORE_INFO and missing:
            return (
                "I need a little more before I can look into this properly. "
                "Could you send me " + _join(missing) + "?"
            )
        if decision == ChatDecision.UNAVAILABLE:
            return (
                "I can't reach our order system at the moment, so I don't "
                "want to guess at your order's status. Nothing has changed on "
                "your order. Please try again shortly, or reply here and a "
                "colleague will pick it up."
            )
        return (
            "Thanks for getting in touch. I'm passing this to a colleague who "
            "can look at it properly, and they will come back to you."
        )

    @staticmethod
    def _ensure_ask(answer: str, missing: list[str]) -> str:
        """
        Append the ask when the answer has not already made it.

        Matched on the distinctive noun rather than the whole phrase, so a
        draft that says "your order reference" counts as having asked for
        "your order number" and the customer is not asked twice in one reply.
        """
        lowered = answer.lower()
        synonyms = {
            "your order number": ("order number", "order reference", "order no"),
            "the email address or phone number on the order, so we can check "
            "it belongs to you": ("email address", "phone number"),
            "a little more about what went wrong": ("what went wrong", "a bit more"),
        }
        outstanding = [
            item for item in missing
            if not any(word in lowered for word in synonyms.get(item, (item,)))
        ]
        if not outstanding:
            return answer

        ask = "Could you also send me " + _join(outstanding) + "?"
        # Before the sign-off, so the reply still ends the way it should.
        marker = "\n\nBest regards,"
        if marker in answer:
            head, _, tail = answer.partition(marker)
            return f"{head}\n\n{ask}{marker}{tail}"
        return f"{answer}\n\n{ask}"

    async def _unavailable(self, conversation_id: str, answer: str) -> ChatResponse:
        await self._record(
            conversation_id, "agent", answer,
            decision=ChatDecision.UNAVAILABLE.value, risk_level=RiskLevel.MEDIUM.value,
        )
        return ChatResponse(
            conversation_id=conversation_id,
            answer=answer,
            decision=ChatDecision.UNAVAILABLE,
            risk_level=RiskLevel.MEDIUM,
            sources=[],
            retrieved_at=_now(),
            needs_more_information=[],
            action_status=ActionStatus.NONE,
        )


def _join(items: list[str]) -> str:
    if len(items) == 1:
        return items[0]
    return ", ".join(items[:-1]) + " and " + items[-1]
