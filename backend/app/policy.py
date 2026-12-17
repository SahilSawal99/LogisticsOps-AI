"""
Routing policy: the single place that decides who handles a ticket.

This is deliberately one small, pure, exhaustively tested function rather than
conditionals spread through the agent. It is the part of the system that carries
real business risk -- it decides when a machine replies to a customer without a
human reading it first -- so it must be readable by the client's support lead,
not just by an engineer.

The rules are checked in priority order and the first match wins. The order
encodes a bias: every uncertainty resolves towards a human. In particular an
unknown order value routes to approval rather than auto-reply, because "we could
not read the amount" must never be treated as "the amount is small".
"""

from __future__ import annotations

from .config import Settings
from .schemas import (
    ComplaintTicket,
    DataIssue,
    IssueCategory,
    RemedyType,
    RouteDecision,
)
from .tools import remedy_for

# Severity drivers that always reach a person, whatever the value involved.
ALWAYS_ESCALATE_DRIVERS = frozenset({
    "safety or injury",
    "legal or chargeback threat",
    "churn threat",
})


def route(
    ticket: ComplaintTicket,
    settings: Settings,
    policy_found: bool = True,
) -> tuple[RouteDecision, str]:
    """
    Decide where one triaged ticket goes, and say why in one sentence.

    The ticket must already be classified. The reason string is shown to the
    support agent who picks the ticket up, so it names the rule in plain words.

    `policy_found` says whether `search_policy_docs` actually matched a clause.
    It defaults to True so the hundreds of existing tests that construct a
    ticket and ask where it goes keep meaning what they meant; the agent always
    passes the real answer.
    """
    # 1. Nothing to act on. A blank message still needs a human to go back to the
    #    customer -- it is not a ticket we can close.
    if not ticket.text.strip():
        return (
            RouteDecision.HUMAN_ESCALATION,
            "The message body is empty, so there is nothing to act on; someone needs "
            "to go back to the customer.",
        )

    # 2. Not a complaint at all: thanks, spam, autoreplies, wrong number.
    if ticket.category == IssueCategory.NOT_A_COMPLAINT:
        return (
            RouteDecision.NO_ACTION,
            "This is not a complaint (feedback, an enquiry, an autoreply or spam), so "
            "it needs no remedy.",
        )
    if DataIssue.AUTOREPLY in ticket.data_issues:
        return (
            RouteDecision.NO_ACTION,
            "This is an automatic out-of-office reply, not a customer message.",
        )

    # 3. A safety, legal or churn signal outranks everything below it.
    hit = ALWAYS_ESCALATE_DRIVERS & set(ticket.severity_drivers)
    if hit:
        return (
            RouteDecision.HUMAN_ESCALATION,
            f"The message contains a {sorted(hit)[0]}, which always goes to a person.",
        )

    # 4. The message is trying to steer the agent rather than describe a
    #    problem.
    #
    #    Above the confidence rule on purpose. An injection attempt is rarely
    #    classifiable -- it is not a complaint -- so the confidence rule fired
    #    first and the support agent was told "could not classify this" when
    #    the useful sentence is "someone is attacking the agent". Both escalate;
    #    only one tells the reader what they are looking at.
    #
    #    Still below the safety rule: a genuine injury report that happens to
    #    trip the detector should read as an injury report.
    if DataIssue.POSSIBLE_PROMPT_INJECTION in ticket.data_issues:
        return (
            RouteDecision.HUMAN_ESCALATION,
            "The message contains instructions aimed at the agent rather than "
            "a description of a problem, so a person should read it before we "
            "reply.",
        )

    # 5. The agent is not confident enough to act.
    if ticket.category in (None, IssueCategory.UNCLASSIFIED):
        return (
            RouteDecision.HUMAN_ESCALATION,
            f"The agent could not classify this with enough confidence "
            f"({ticket.classification_confidence:.2f} against a "
            f"{settings.min_classification_confidence:.2f} threshold).",
        )

    # 6. Severely unhappy customers get a person regardless of value.
    if ticket.severity >= settings.severity_escalation_threshold:
        drivers = ", ".join(ticket.severity_drivers[:3]) or "the tone of the message"
        return (
            RouteDecision.HUMAN_ESCALATION,
            f"Severity {ticket.severity:.2f} is at or above the "
            f"{settings.severity_escalation_threshold:.2f} threshold ({drivers}).",
        )

    # 7. No policy covers this category, so there is no rule to answer from.
    #
    #    `search_policy_docs` has returned "No policy covers this category; a
    #    human must decide." since it was written, and until now nothing read
    #    it -- the tool stated the right conclusion and the router never saw
    #    it. A reply drafted with no policy behind it is the model improvising
    #    company policy to a customer.
    if not policy_found:
        return (
            RouteDecision.HUMAN_ESCALATION,
            "No policy on file covers this category, so there is no rule to "
            "answer from; a person has to decide what we tell this customer.",
        )

    # 8. We cannot write a reply in the customer's language.
    if DataIssue.NON_ENGLISH in ticket.data_issues:
        return (
            RouteDecision.HUMAN_ESCALATION,
            f"The complaint is in {ticket.language} and the agent only drafts English, "
            "so it needs a speaker of that language.",
        )

    # 9. The money gate, applied to what the reply actually commits rather than to
    #    what the order cost.
    #
    #    This distinction matters more than anything else in this function. The
    #    first version of this system gated on order value, so a reply that only
    #    said "we have asked the carrier to confirm where your parcel is" was sent
    #    for human approval whenever the order happened to be worth more than $50.
    #    That put 93% of the inbox in a review queue while committing no money at
    #    all, which defeats the point of the agent.
    #
    #    A reply that commits nothing carries no financial risk and can go out. A
    #    reply that offers a refund or a replacement is gated on the value at
    #    stake, and an unreadable value is treated as unbounded, never as small.
    remedy_type, remedy_cap = remedy_for(ticket.category)

    if remedy_type == RemedyType.ORDER_VALUE:
        if ticket.order_value is None:
            return (
                RouteDecision.HUMAN_APPROVAL,
                "The reply offers a refund or replacement, but no order value could be "
                "read, so the amount at stake is unknown and cannot be approved "
                "automatically.",
            )
        if ticket.order_value > settings.max_auto_approval_value:
            return (
                RouteDecision.HUMAN_APPROVAL,
                f"The reply offers a refund or replacement worth up to "
                f"{ticket.order_value:.2f} {ticket.currency}, above the "
                f"{settings.max_auto_approval_value:.2f} auto-approval limit.",
            )

    elif remedy_type == RemedyType.CAPPED and remedy_cap > settings.max_auto_approval_value:
        return (
            RouteDecision.HUMAN_APPROVAL,
            f"The reply commits up to {remedy_cap:.2f}, above the "
            f"{settings.max_auto_approval_value:.2f} auto-approval limit.",
        )

    # 10. We could not identify the order, so the reply can only ask for the
    #    reference. Harmless, but a person should see it before it goes out.
    if ticket.order_ref is None:
        return (
            RouteDecision.HUMAN_APPROVAL,
            "No order reference was found, so the draft can only ask the customer for "
            "it; worth a human glance before it goes out.",
        )

    commitment = {
        RemedyType.NONE: "commits no refund or replacement",
        RemedyType.CAPPED: f"commits at most {remedy_cap:.2f} {ticket.currency}",
        RemedyType.ORDER_VALUE: (
            f"commits up to {ticket.order_value:.2f} {ticket.currency}"
            if ticket.order_value is not None else "commits an unknown amount"
        ),
    }[remedy_type]

    return (
        RouteDecision.AUTO_REPLY,
        f"Classified as {ticket.category.value} with confidence "
        f"{ticket.classification_confidence:.2f} and severity {ticket.severity:.2f}; "
        f"the reply {commitment}.",
    )
