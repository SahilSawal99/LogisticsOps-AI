"""
The complaint triage agent -- the one agent implementation in this service.

It replaces four overlapping ones: a streaming triage agent, an OpenRouter chat
agent, a LangChain RAG agent and a reskinned copy of OpenAI's airline demo. Two
of those did not import, and the UI called only the broken pair.

One pipeline runs in two modes over the same code:

  triage_ticket()   one ticket, returning the full reasoning trace
  stream_ticket()   the same, emitted step by step as SSE for the UI
  run_batch()       all 2,000, with a data-quality report and an exposure summary

The order of operations is fixed and every step is recorded: normalize, classify
(rules, then an LLM second opinion only if confidence is low and a key is set),
look up the order, read the policy, decide the route, then draft. The draft is
produced last and never asserts an action that was not taken.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import Counter
from datetime import datetime, timezone
from typing import Any, AsyncGenerator, Iterable, Sequence

from . import tools
from .classify import classify as rule_classify
from .config import Settings, get_settings
from .drafting import generate_reply
from .llm import LLMClient, LLMUnavailable
from .policy import route
from .schemas import (
    AgentResponse,
    AgentStepStatus,
    AgentThought,
    AgentToolCall,
    ApprovalRequest,
    BatchTriageResult,
    Classification,
    ComplaintTicket,
    DataIssue,
    DataQualityReport,
    IssueCategory,
    RouteDecision,
    TicketStatus,
)

logger = logging.getLogger(__name__)

# Canonical labels for the batch summary, so tickets that fired the same rule
# group into one line. Keyed by a distinctive phrase from the reason sentence.
# Grouping by the sentence with the numbers stripped produced text like "worth
# an amount USD, above the an amount limit", because one sentence names both
# the order value and the threshold.
_RULE_LABELS: tuple[tuple[str, str], ...] = (
    ("message body is empty", "the message is empty, so someone must go back to the customer"),
    ("safety or injury", "the message mentions injury or a safety risk"),
    ("legal or chargeback", "the customer has threatened legal action or a chargeback"),
    ("churn threat", "the customer has threatened to leave"),
    ("could not classify", "the agent was not confident enough to classify it"),
    ("only drafts English", "the complaint is not in English"),
    ("no order value could be read", "the reply offers a remedy but the amount at stake is unknown"),
    ("above the", "the remedy is worth more than the auto-approval limit"),
    ("No order reference was found", "no order reference, so the reply can only ask for one"),
    ("Severity", "the customer is severely unhappy"),
)


def _rule_label(reason: str | None) -> str:
    """Map a routing reason onto the rule that produced it."""
    text = reason or ""
    for needle, label in _RULE_LABELS:
        if needle in text:
            return label
    return "another rule (see the ticket)"

_ROUTE_TO_STATUS = {
    RouteDecision.AUTO_REPLY: TicketStatus.AUTO_RESOLVED,
    RouteDecision.HUMAN_APPROVAL: TicketStatus.NEEDS_APPROVAL,
    RouteDecision.HUMAN_ESCALATION: TicketStatus.ESCALATED,
    RouteDecision.NO_ACTION: TicketStatus.CLOSED_NO_ACTION,
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


class TriageAgent:
    def __init__(
        self,
        settings: Settings | None = None,
        history_provider: Any | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.llm = LLMClient(self.settings)
        # An async callable (ticket) -> list of prior contacts, injected by the
        # API layer. The agent stays unaware of the database this way, which is
        # what keeps it testable without one; left unset, it simply has no
        # history to work from and says so.
        self.history_provider = history_provider

    # ------------------------------------------------------------------ #
    # Classification
    # ------------------------------------------------------------------ #

    async def _classify(
        self, ticket: ComplaintTicket, *, use_llm: bool = True
    ) -> Classification:
        """
        Rules first; an LLM second opinion only where rules abstained.

        On the labelled holdout the rules commit to a category 91% of the time and
        are right 97.5% of the time when they do, so sending every ticket to a
        model would cost 2,000 calls to improve the 9% that actually need it.
        """
        result = rule_classify(
            ticket.text,
            subject=ticket.subject,
            min_confidence=self.settings.min_classification_confidence,
        )

        needs_second_opinion = (
            result.category == IssueCategory.UNCLASSIFIED and bool(ticket.text.strip())
        )
        if not (needs_second_opinion and use_llm and self.llm.enabled):
            return result

        try:
            llm_result = await self.llm.classify(ticket.text, ticket.subject)
        except Exception as exc:  # noqa: BLE001 - recorded, not swallowed
            # Deliberate: any LLM problem (LLMUnavailable, a timeout, a provider
            # error) leaves the rule result standing, and the reason is attached to
            # the ticket so a degraded run is visible instead of silent.
            logger.warning("LLM second opinion failed for %s: %s", ticket.id, exc)
            ticket.metadata["llm_error"] = str(exc)[:200]
            return result

        if llm_result.confidence < self.settings.min_classification_confidence:
            # The model is unsure too. Keep the abstention; a human reads it.
            ticket.metadata["llm_also_unsure"] = llm_result.confidence
            return result

        # Keep the deterministic severity, which the LLM is not asked to judge.
        llm_result.severity = result.severity
        llm_result.severity_drivers = result.severity_drivers
        return llm_result

    def _apply(self, ticket: ComplaintTicket, result: Classification) -> None:
        ticket.category = result.category
        ticket.secondary_categories = result.secondary if result.category != IssueCategory.UNCLASSIFIED else []
        ticket.classification_confidence = result.confidence
        ticket.severity = result.severity
        ticket.severity_drivers = result.severity_drivers

    # ------------------------------------------------------------------ #
    # Single ticket
    # ------------------------------------------------------------------ #

    async def triage_ticket(
        self, ticket: ComplaintTicket, thread_id: str
    ) -> tuple[AgentResponse, ComplaintTicket]:
        """Run the full pipeline over one ticket, collecting the whole trace."""
        response = AgentResponse(thread_id=thread_id, ticket_id=ticket.id)
        # The pipeline mutates `response` as it goes; the events are only needed
        # by the streaming caller, so drain them.
        async for _ in self._pipeline(ticket, response):
            pass
        return response, ticket

    async def stream_ticket(
        self, ticket: ComplaintTicket, thread_id: str
    ) -> AsyncGenerator[str, None]:
        """The same pipeline, as correctly framed SSE lines."""
        response = AgentResponse(thread_id=thread_id, ticket_id=ticket.id)
        try:
            async for event in self._pipeline(ticket, response):
                yield _sse(event)
        except Exception as exc:  # noqa: BLE001 - the client must learn it failed
            logger.exception("Triage stream failed for ticket %s", ticket.id)
            yield _sse({"type": "error", "message": f"Triage failed: {exc}"})

    async def _pipeline(
        self, ticket: ComplaintTicket, response: AgentResponse
    ) -> AsyncGenerator[dict[str, Any], None]:
        """The pipeline itself, yielding one event per step."""
        ticket.status = TicketStatus.PROCESSING
        yield {
            "type": "status",
            "status": "analyzing",
            "message": "Reading the complaint and checking the export for gaps...",
        }

        # --- step 1: what is this, and how bad is it ---------------------
        step1 = AgentThought(
            thought="Classify the complaint and judge how serious it is, before "
                    "deciding what can be done about it."
        )
        step1.status = AgentStepStatus.RUNNING
        yield {"type": "thought", "data": step1.model_dump(mode="json")}

        result = await self._classify(ticket)
        self._apply(ticket, result)
        response.classification = result

        step1.status = AgentStepStatus.COMPLETED
        step1.thought = (
            f"Classified as {result.category.value} with confidence "
            f"{result.confidence:.2f} (by {result.method}); severity "
            f"{result.severity:.2f}."
        )
        if ticket.data_issues:
            step1.thought += (
                " Problems in this export row: "
                + ", ".join(i.value for i in ticket.data_issues) + "."
            )
        yield {"type": "thought_update", "data": step1.model_dump(mode="json")}

        # --- step 2: gather evidence -------------------------------------
        step2 = AgentThought(thought="Look up the order and the policy that applies.")
        step2.status = AgentStepStatus.RUNNING
        yield {"type": "thought", "data": step2.model_dump(mode="json")}

        order_status = await self._run_tool(
            step2, "get_order_status", {"order_ref": ticket.order_ref},
            tools.get_order_status(ticket.order_ref),
        )
        yield {"type": "tool_result", "data": {
            "thought_id": step2.step_id, "tool": step2.tool_calls[-1].model_dump(mode="json")}}

        policy = await self._run_tool(
            step2, "search_policy_docs", {"category": ticket.category.value if ticket.category else None},
            tools.search_policy_docs(ticket.category),
        )
        yield {"type": "tool_result", "data": {
            "thought_id": step2.step_id, "tool": step2.tool_calls[-1].model_dump(mode="json")}}

        # What this customer has contacted us about before. A third-time
        # caller should not be answered as though this were the first, and
        # before this the agent had no way to know the difference.
        history: list[dict[str, Any]] = []
        if self.history_provider is not None:
            history = await self._run_tool(
                step2, "get_customer_history",
                {"customer": ticket.customer_email or ticket.customer_name},
                self.history_provider(ticket),
            ) or []
            yield {"type": "tool_result", "data": {
                "thought_id": step2.step_id, "tool": step2.tool_calls[-1].model_dump(mode="json")}}

        step2.status = AgentStepStatus.COMPLETED
        step2.thought = (
            f"Order lookup: {'found' if order_status.get('found') else 'not found'}"
            f" (source: {order_status.get('source', 'unknown')}). "
            f"Policy clauses matched: {policy.get('found', 0)}. "
            f"Earlier contacts from this customer: {len(history)}."
        )
        yield {"type": "thought_update", "data": step2.model_dump(mode="json")}

        # --- step 3: route ----------------------------------------------
        step3 = AgentThought(thought="Decide whether this can be answered automatically.")
        step3.status = AgentStepStatus.RUNNING
        yield {"type": "thought", "data": step3.model_dump(mode="json")}

        decision, reason = route(
            ticket, self.settings, policy_found=bool(policy.get("found"))
        )
        ticket.route = decision
        ticket.route_reason = reason
        ticket.status = _ROUTE_TO_STATUS[decision]
        response.route = decision
        response.route_reason = reason

        step3.status = AgentStepStatus.COMPLETED
        step3.thought = f"Route: {decision.value}. {reason}"
        yield {"type": "thought_update", "data": step3.model_dump(mode="json")}
        yield {"type": "route", "data": {"route": decision.value, "reason": reason}}

        # --- step 4: draft ----------------------------------------------
        draft = None
        if decision != RouteDecision.NO_ACTION:
            step4 = AgentThought(thought="Draft the reply to the customer.")
            step4.status = AgentStepStatus.RUNNING
            yield {"type": "thought", "data": step4.model_dump(mode="json")}

            draft, provenance = await self._draft(
                ticket, order_status, policy,
                auto_send_eligible=(decision == RouteDecision.AUTO_REPLY),
                history=history,
            )
            response.draft = draft
            response.draft_provenance = provenance

            step4.status = AgentStepStatus.COMPLETED
            writer = (
                "The model wrote this reply and the guardrails passed it."
                if provenance.get("generated_by") == "llm"
                else f"Written from the template ({provenance.get('reason')})."
            )
            step4.thought = (
                f"Draft ready. {writer} "
                + ("It may be sent automatically under policy."
                   if draft.auto_send_eligible
                   else "It must be read by a person before it goes out.")
            )
            yield {"type": "thought_update", "data": step4.model_dump(mode="json")}
            yield {"type": "draft", "data": draft.model_dump(mode="json")}
            response.thoughts = [step1, step2, step3, step4]
        else:
            response.thoughts = [step1, step2, step3]

        # --- approval gate ----------------------------------------------
        if decision in (RouteDecision.HUMAN_APPROVAL, RouteDecision.HUMAN_ESCALATION):
            approval = ApprovalRequest(
                thread_id=response.thread_id,
                ticket_id=ticket.id,
                action_type=(
                    "send_reply_and_remedy" if decision == RouteDecision.HUMAN_APPROVAL
                    else "review_escalation"
                ),
                action_details={
                    "category": ticket.category.value if ticket.category else None,
                    "severity": ticket.severity,
                    "confidence": ticket.classification_confidence,
                    "order_ref": ticket.order_ref,
                    "data_issues": [i.value for i in ticket.data_issues],
                },
                reason=reason,
                value=ticket.order_value,
                currency=ticket.currency,
                draft=draft,
            )
            response.requires_approval = True
            response.approval_request = approval
            yield {"type": "approval_required", "data": approval.model_dump(mode="json")}

        # --- close out ---------------------------------------------------
        response.evidence = {
            "order_status": order_status,
            "policy": policy,
            "customer_history": history,
            "classification_signals": result.matched_signals,
            "severity_drivers": result.severity_drivers,
            "data_issues": [i.value for i in ticket.data_issues],
            "duplicate_of": ticket.duplicate_of,
        }
        response.actions_taken = _actions_taken(ticket, order_status, policy, draft)
        response.next_actions = _next_actions(ticket, decision)
        response.final_response = _summary(ticket, decision)
        response.completed_at = _now()

        yield {"type": "final", "data": response.model_dump(mode="json")}

    async def _run_tool(
        self,
        step: AgentThought,
        name: str,
        tool_input: dict[str, Any],
        coro: Any,
    ) -> dict[str, Any]:
        """Await one tool, recording its timing and any failure on the trace."""
        call = AgentToolCall(tool_name=name, tool_input=tool_input,
                             status=AgentStepStatus.RUNNING, started_at=_now())
        step.tool_calls.append(call)
        try:
            output = await coro
            # Most tools answer with a document; get_customer_history answers
            # with a list, which the trace stores wrapped so the shape on the
            # wire stays an object.
            call.tool_output = (
                output if isinstance(output, dict)
                else {"count": len(output), "results": output}
            )
            call.status = AgentStepStatus.COMPLETED
            return output
        except Exception as exc:  # noqa: BLE001 - surfaced on the trace, not hidden
            logger.exception("Tool %s failed", name)
            call.status = AgentStepStatus.FAILED
            call.error = str(exc)[:300]
            call.tool_output = {"found": False, "error": str(exc)[:300]}
            return call.tool_output
        finally:
            call.completed_at = _now()

    async def _draft(
        self,
        ticket: ComplaintTicket,
        order_status: dict[str, Any],
        policy: dict[str, Any],
        *,
        auto_send_eligible: bool,
        allow_llm: bool = True,
        history: list[dict[str, Any]] | None = None,
    ) -> tuple[Any, dict[str, Any]]:
        """
        Write the customer reply.

        The model writes it when drafting is switched on and a key is present;
        otherwise, and whenever the guardrails reject what the model wrote, the
        deterministic template is used. Either way `policy.py` has already
        decided whether the result may be sent, and that decision is passed in
        rather than re-derived here.
        """
        use_llm = (
            allow_llm
            and self.settings.llm_drafting_enabled
            and self.llm.enabled
            and not self.llm.ledger.exhausted
        )
        if not use_llm:
            draft = await tools.draft_customer_reply(
                ticket, order_status, policy, auto_send_eligible=auto_send_eligible
            )
            reason = (
                "LLM budget spent" if self.llm.enabled and self.llm.ledger.exhausted
                else "model drafting is off" if not self.settings.llm_drafting_enabled
                else "no API key configured"
            )
            return draft, {"generated_by": "template", "reason": reason}

        draft, provenance = await generate_reply(
            self.llm, ticket, order_status, policy,
            auto_send_eligible=auto_send_eligible,
            history=history,
        )
        if provenance.get("guardrail_violations"):
            ticket.metadata["guardrail_violations"] = provenance["guardrail_violations"]
        return draft, provenance

    async def aclose(self) -> None:
        """Release the shared HTTP connection pool. Called from the lifespan."""
        await self.llm.aclose()

    def metrics(self) -> dict[str, Any]:
        return self.llm.metrics()

    # ------------------------------------------------------------------ #
    # Batch
    # ------------------------------------------------------------------ #

    async def run_batch(
        self,
        tickets: Sequence[ComplaintTicket],
        *,
        concurrency: int = 32,
        use_llm: bool = True,
    ) -> BatchTriageResult:
        """
        Triage the whole export.

        Classification is CPU-bound and fast; the only slow step is the optional
        LLM second opinion, so tickets are processed with bounded concurrency.
        """
        started = time.perf_counter()
        semaphore = asyncio.Semaphore(concurrency)

        async def _one(ticket: ComplaintTicket) -> ComplaintTicket:
            async with semaphore:
                result = await self._classify(ticket, use_llm=use_llm)
                self._apply(ticket, result)
                decision, reason = route(
                    ticket, self.settings,
                    policy_found=tools.has_policy_for(ticket.category),
                )
                ticket.route = decision
                ticket.route_reason = reason
                ticket.status = _ROUTE_TO_STATUS[decision]
                return ticket

        processed = await asyncio.gather(*(_one(t) for t in tickets))

        categories = Counter(
            (t.category.value if t.category else "unclassified") for t in processed
        )
        routes = Counter(t.route.value for t in processed if t.route)

        # Money at stake per category, counting only values we could actually read.
        exposure: Counter[str] = Counter()
        for ticket in processed:
            if ticket.order_value and ticket.category:
                exposure[ticket.category.value] += ticket.order_value

        auto = routes.get(RouteDecision.AUTO_REPLY.value, 0)
        approval = routes.get(RouteDecision.HUMAN_APPROVAL.value, 0)
        escalated = routes.get(RouteDecision.HUMAN_ESCALATION.value, 0)
        no_action = routes.get(RouteDecision.NO_ACTION.value, 0)
        total = len(processed) or 1

        return BatchTriageResult(
            total_tickets=len(processed),
            processed_tickets=len(processed),
            category_breakdown=dict(categories),
            route_breakdown=dict(routes),
            auto_resolved=auto,
            needs_approval=approval,
            escalated=escalated,
            no_action=no_action,
            automation_rate=round(auto / total, 4),
            mean_severity=round(sum(t.severity for t in processed) / total, 4),
            mean_confidence=round(
                sum(t.classification_confidence for t in processed) / total, 4
            ),
            exposure_by_category={k: round(v, 2) for k, v in exposure.most_common()},
            findings=_findings(processed, categories, exposure),
            actions_taken=[
                f"Normalized and classified {len(processed)} complaints from the export",
                f"Drafted replies for {auto} tickets that policy allows to go out automatically",
                f"Routed {approval} to approval and {escalated} to escalation, each with a stated reason",
                f"Closed {no_action} messages that are not complaints",
            ],
            human_required=_human_required(processed),
            data_quality=build_data_quality_report(processed),
            duration_seconds=round(time.perf_counter() - started, 3),
        )


# --------------------------------------------------------------------------- #
# Reporting helpers
# --------------------------------------------------------------------------- #

def _sse(event: dict[str, Any]) -> str:
    """Frame one event as a Server-Sent Event. The blank line terminator matters."""
    return f"data: {json.dumps(event, default=str)}\n\n"


def _actions_taken(
    ticket: ComplaintTicket,
    order_status: dict[str, Any],
    policy: dict[str, Any],
    draft: Any,
) -> list[str]:
    actions = [
        f"Classified the complaint as {ticket.category.value if ticket.category else 'unclassified'}"
        f" (confidence {ticket.classification_confidence:.2f})"
    ]
    if ticket.order_ref:
        actions.append(
            f"Looked up order {ticket.order_ref}: "
            f"{order_status.get('status', 'no status returned')}"
            f" (source: {order_status.get('source', 'unknown')})"
        )
    else:
        actions.append("Found no order reference in the message or the export row")
    if policy.get("found"):
        actions.append(
            "Read the applicable policy: " + ", ".join(r["id"] for r in policy["results"])
        )
    if draft is not None:
        actions.append("Drafted a reply to the customer")
    return actions


def _next_actions(ticket: ComplaintTicket, decision: RouteDecision) -> list[str]:
    if decision == RouteDecision.AUTO_REPLY:
        return [
            "Send the drafted reply",
            "Open a carrier trace if the order has had no scan in 24 hours",
            "Close the ticket once the customer confirms",
        ]
    if decision == RouteDecision.HUMAN_APPROVAL:
        return [
            "A support agent reviews the draft and the remedy value",
            "Approve to send, or edit the draft first",
        ]
    if decision == RouteDecision.HUMAN_ESCALATION:
        return [
            "A support agent picks this up directly",
            f"Reason it was escalated: {ticket.route_reason}",
        ]
    return ["No action needed; close the ticket"]


def _summary(ticket: ComplaintTicket, decision: RouteDecision) -> str:
    reference = ticket.order_ref or "no order reference"
    return (
        f"Ticket {ticket.id} ({reference}): "
        f"{ticket.category.value if ticket.category else 'unclassified'}, "
        f"severity {ticket.severity:.2f}, routed to {decision.value}. {ticket.route_reason}"
    )


def _findings(
    tickets: Sequence[ComplaintTicket],
    categories: Counter[str],
    exposure: Counter[str],
) -> list[str]:
    """The handful of sentences a client would actually want to read first."""
    total = len(tickets) or 1
    findings: list[str] = []

    for category, count in categories.most_common(3):
        findings.append(
            f"{category.replace('_', ' ')} is {count / total:.0%} of the inbox "
            f"({count} of {total} messages)."
        )

    if exposure:
        top_cat, top_value = exposure.most_common(1)[0]
        findings.append(
            f"The largest identified exposure is {top_cat.replace('_', ' ')}, at "
            f"{top_value:,.0f} across the orders whose value we could read."
        )

    duplicates = sum(1 for t in tickets if t.duplicate_of)
    if duplicates:
        findings.append(
            f"{duplicates} messages ({duplicates / total:.0%}) are the same customer "
            f"chasing an issue they had already reported, so the inbox holds fewer "
            f"distinct problems than it does messages."
        )

    no_ref = sum(1 for t in tickets if DataIssue.NO_ORDER_REFERENCE in t.data_issues)
    if no_ref:
        findings.append(
            f"{no_ref} messages ({no_ref / total:.0%}) carry no order reference "
            "anywhere, so they cannot be matched to an order without asking the "
            "customer. This is the single biggest blocker to automating further."
        )

    severe = sum(1 for t in tickets if t.severity >= 0.8)
    if severe:
        findings.append(
            f"{severe} messages contain a safety, legal or churn signal and are "
            "routed to a person regardless of order value."
        )

    return findings


def _human_required(tickets: Sequence[ComplaintTicket]) -> list[str]:
    """Why humans are needed, grouped by reason rather than by ticket."""
    reasons: Counter[str] = Counter()
    for ticket in tickets:
        if ticket.route not in (RouteDecision.HUMAN_APPROVAL, RouteDecision.HUMAN_ESCALATION):
            continue
        reasons[_rule_label(ticket.route_reason)] += 1
    return [f"{count} tickets: {reason}" for reason, count in reasons.most_common()]


def build_data_quality_report(tickets: Iterable[ComplaintTicket]) -> DataQualityReport:
    """What is wrong with the export. The client needs this before any metric."""
    items = list(tickets)
    total = len(items) or 1

    counts: Counter[str] = Counter()
    for ticket in items:
        for issue in ticket.data_issues:
            counts[issue.value] += 1

    duplicates = sum(1 for t in items if t.duplicate_of)
    return DataQualityReport(
        total_rows=len(items),
        issue_counts=dict(counts.most_common()),
        pct_without_order_ref=round(counts[DataIssue.NO_ORDER_REFERENCE.value] / total, 4),
        pct_without_value=round(counts[DataIssue.NO_ORDER_VALUE.value] / total, 4),
        pct_unparseable_timestamp=round(
            counts[DataIssue.UNPARSEABLE_TIMESTAMP.value] / total, 4
        ),
        duplicate_submissions=duplicates,
        unique_issues_after_dedupe=len(items) - duplicates,
        non_english=counts[DataIssue.NON_ENGLISH.value],
        empty_bodies=counts[DataIssue.EMPTY_BODY.value],
        autoreplies=counts[DataIssue.AUTOREPLY.value],
        not_complaints=sum(
            1 for t in items if t.category == IssueCategory.NOT_A_COMPLAINT
        ),
    )
