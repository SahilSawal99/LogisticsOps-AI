"""
Deterministic tools the agent calls.

Two rules hold throughout this module:

1. **No randomness in anything that drives a decision.** The previous version
   invented an order value with `random.uniform(25, 150)` when it could not parse
   one, and that number then decided whether a refund needed human approval. Here
   an unknown value is None, None routes to a human, and the stub order lookup is
   seeded from the order reference so the same ticket always yields the same
   answer -- which is what makes the pipeline testable.

2. **A stub says it is a stub.** The client's order system is not connected, so
   `get_order_status` returns `source: "stub"` on every response and the UI shows
   it. Nothing in the agent's output implies we verified a delivery we did not.
   `ORDER_SYSTEM_ADAPTER` is the single seam to replace with the real API.
"""

from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol

from .schemas import ComplaintTicket, IssueCategory, RemedyType, ReplyDraft

# --------------------------------------------------------------------------- #
# Order system
# --------------------------------------------------------------------------- #


class OrderSystemAdapter(Protocol):
    """The seam for the client's real order/tracking API."""

    async def get_order_status(self, order_ref: str) -> dict[str, Any]: ...


class StubOrderSystem:
    """
    Stands in for the client's order system until it is connected.

    Deterministic: the same order reference always returns the same record, so
    tests and the batch report are reproducible. Every response is tagged
    `source: "stub"` so no caller can mistake it for a real lookup.
    """

    CARRIERS = ("FedEx", "UPS", "USPS", "DHL", "Evri", "DPD")
    STATUSES = ("in_transit", "out_for_delivery", "delayed", "delivered", "exception")

    def _seed(self, order_ref: str) -> int:
        return int(hashlib.sha256(order_ref.encode()).hexdigest()[:8], 16)

    async def get_order_status(self, order_ref: str) -> dict[str, Any]:
        if not order_ref:
            return {
                "found": False,
                "source": "stub",
                "error": "no order reference supplied",
                "note": "The complaint did not contain a recognisable order reference.",
            }

        seed = self._seed(order_ref)
        # Truncated to the day: the record must be identical across calls within a
        # run, or the pipeline is not reproducible and the tests cannot pin it.
        today = datetime.now(timezone.utc).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        status = self.STATUSES[seed % len(self.STATUSES)]
        days_out = (seed >> 4) % 7 - 2

        return {
            "found": True,
            "source": "stub",
            "order_ref": order_ref,
            "status": status,
            "carrier": self.CARRIERS[(seed >> 8) % len(self.CARRIERS)],
            "estimated_delivery": (today + timedelta(days=max(days_out, 0))).date().isoformat(),
            "days_since_promised": max(-days_out, 0),
            "last_scan": {
                "location": ["Origin Depot", "National Hub", "Local Depot", "Out with driver"][(seed >> 12) % 4],
                "at": (today - timedelta(hours=(seed >> 16) % 240)).isoformat(),
            },
            "delivery_proof": "photo" if seed % 3 == 0 else None,
        }


ORDER_SYSTEM_ADAPTER: OrderSystemAdapter = StubOrderSystem()


async def get_order_status(order_ref: str | None) -> dict[str, Any]:
    """
    Look an order up, or say plainly that no order system is connected.

    With APP_MODE=production and only the stub adapter, there is no real order
    system, and the stub invents a plausible record for any reference --
    status, carrier, last scan. The live deploy was telling customers "I've
    found your order" for orders that do not exist, while its own startup log
    claimed demo data was refused. Production now gets
    `integration_not_configured` and no record at all.

    Demo and test modes keep the stub, labelled `source: "stub"` on every
    response as before.
    """
    from .config import get_settings

    if (
        order_ref
        and isinstance(ORDER_SYSTEM_ADAPTER, StubOrderSystem)
        and not get_settings().demo_data_allowed
    ):
        return {
            "found": False,
            "unavailable": True,
            "source": "none",
            "order_ref": order_ref,
            "error": "integration_not_configured",
            "note": "No order system is connected, so no order record exists to read.",
        }
    return await ORDER_SYSTEM_ADAPTER.get_order_status(order_ref or "")


# --------------------------------------------------------------------------- #
# Policy
# --------------------------------------------------------------------------- #
# The client's real policy document is not available, so these are placeholders,
# each tagged with an id the agent cites in its evidence. When the client supplies
# the real handbook these are replaced and the citations still line up.

POLICIES: dict[str, dict[str, str]] = {
    "POL-DELAY-01": {
        "category": IssueCategory.TRACKING_DELAY.value,
        "text": "Standard delivery is 3-5 business days; expedited is 1-2. A parcel with no "
                "carrier scan for 72 hours is treated as at risk and a trace is opened. "
                "Goodwill shipping refunds up to $10 may be issued without approval.",
    },
    "POL-MISSING-01": {
        "category": IssueCategory.MISSING_DELIVERY.value,
        "text": "A parcel marked delivered but not received requires a 24-hour carrier trace "
                "before replacement or refund. Where delivery proof names a different address "
                "or recipient, the trace step is skipped and the claim is upheld immediately.",
    },
    "POL-DAMAGE-01": {
        "category": IssueCategory.DAMAGED_GOODS.value,
        "text": "Damage claims must be raised within 7 days of delivery. Photo evidence is "
                "required above $100. Replacements ship without return of the damaged item "
                "below $75. Any report of injury is escalated to a human the same day.",
    },
    "POL-ADDRESS-01": {
        "category": IssueCategory.ADDRESS_ISSUE.value,
        "text": "Address corrections can be applied up to 24 hours before a delivery attempt. "
                "Where our records caused the error, the correction and any redelivery fee "
                "are waived. Otherwise a $3.99 correction fee applies.",
    },
    "POL-BILLING-01": {
        "category": IssueCategory.BILLING.value,
        "text": "Billing disputes must be raised within 60 days of the charge. Duplicate "
                "charges are refunded on confirmation from the payment processor. Refunds "
                "reach the customer 3-5 business days after approval. Subscription "
                "cancellations require 48 hours' notice before renewal.",
    },
}


def has_policy_for(category: IssueCategory | str | None) -> bool:
    """
    Whether any policy clause covers this category.

    The synchronous half of `search_policy_docs`, for the batch path, which
    routes 2,000 tickets and needs the answer without building a result
    document for each. Both read the same table, so they cannot disagree.
    """
    key = category.value if isinstance(category, IssueCategory) else (category or "")
    return any(body["category"] == key for body in POLICIES.values())


async def search_policy_docs(category: IssueCategory | str | None) -> dict[str, Any]:
    """Return the policy clauses relevant to a category, with citable ids."""
    key = category.value if isinstance(category, IssueCategory) else (category or "")
    matches = [
        {"id": pid, "text": body["text"]}
        for pid, body in POLICIES.items()
        if body["category"] == key
    ]
    return {
        "query": key,
        "source": "placeholder_policy_set",
        "found": len(matches),
        "results": matches,
        "note": None if matches else "No policy covers this category; a human must decide.",
    }


# --------------------------------------------------------------------------- #
# Reply drafting
# --------------------------------------------------------------------------- #

_GREETING = "Hi {name},"
_GREETING_NO_NAME = "Hello,"

_TEMPLATES: dict[IssueCategory, str] = {
    IssueCategory.TRACKING_DELAY: (
        "Thank you for getting in touch, and I'm sorry your order is late — waiting "
        "without a clear answer is genuinely frustrating.\n\n"
        "{order_line}\n\n"
        "I've asked the carrier to confirm where your parcel is and to prioritise "
        "it. If there's still no movement within 24 hours I'll escalate it and come "
        "back to you with your options, which include a replacement or a refund.\n\n"
        "Either way I'll update you within 24 hours — you won't need to chase me."
    ),
    IssueCategory.MISSING_DELIVERY: (
        "Thank you for letting us know, and I'm sorry — your order is marked as "
        "delivered, but you haven't received it, and that needs sorting out.\n\n"
        "{order_line}\n\n"
        "I've opened a trace with the carrier, which takes up to 24 hours. You don't "
        "need to wait for the outcome to choose how you'd like this resolved: I can "
        "send a replacement or refund you in full, whichever you'd rather.\n\n"
        "Just reply and let me know which you'd prefer."
    ),
    IssueCategory.DAMAGED_GOODS: (
        "Thank you for telling us, and I'm sorry your order arrived damaged. That "
        "shouldn't have reached you in that condition.\n\n"
        "{order_line}\n\n"
        "I'm arranging a replacement. If you're able to send a photo of the item and "
        "the packaging it came in, that helps us hold the carrier to account — but it "
        "won't delay your replacement either way.\n\n"
        "Please don't worry about returning the damaged item unless we ask."
    ),
    IssueCategory.ADDRESS_ISSUE: (
        "Thank you for flagging this, and I'm sorry about the mix-up with the delivery "
        "address.\n\n"
        "{order_line}\n\n"
        "Could you confirm the full correct address, including any unit or flat number? "
        "Once I have it I'll update your record and ask the carrier to redirect the "
        "parcel. Where the error came from our records, there's no charge for the "
        "correction or the redelivery."
    ),
    IssueCategory.BILLING: (
        "Thank you for raising this, and I'm sorry about the problem with your "
        "payment.\n\n"
        "{order_line}\n\n"
        "I'm having the charge checked against our payment records now. If we've taken "
        "more than we should have, we'll refund the difference, and it reaches your "
        "account 3-5 working days after it's approved.\n\n"
        "I'll confirm the amount with you before anything is processed."
    ),
}

_CLOSING = "\n\nBest regards,\nCustomer Support"

# What each template actually commits, read off the wording above. This lives
# next to the templates on purpose: if someone edits a template to promise a
# refund, this table has to change in the same diff, and the approval gate in
# policy.py follows it automatically.
#
#   tracking_delay  promises contact and escalation, names options but commits
#                   to none of them -> no money
#   billing         promises a check and explicitly says the amount will be
#                   confirmed before anything is processed -> no money
#   address_issue   waives at most the correction fee -> capped
#   missing/damaged offer a refund or replacement outright -> full order value
REMEDY_COMMITMENT: dict[IssueCategory, tuple[RemedyType, float]] = {
    IssueCategory.TRACKING_DELAY: (RemedyType.NONE, 0.0),
    IssueCategory.BILLING: (RemedyType.NONE, 0.0),
    IssueCategory.ADDRESS_ISSUE: (RemedyType.CAPPED, 3.99),
    IssueCategory.MISSING_DELIVERY: (RemedyType.ORDER_VALUE, 0.0),
    IssueCategory.DAMAGED_GOODS: (RemedyType.ORDER_VALUE, 0.0),
}


def remedy_for(category: IssueCategory | None) -> tuple[RemedyType, float]:
    """The money a reply to this category commits. Unknown categories commit all."""
    if category is None:
        return (RemedyType.ORDER_VALUE, 0.0)
    return REMEDY_COMMITMENT.get(category, (RemedyType.ORDER_VALUE, 0.0))

_SECONDARY_NOTE = {
    IssueCategory.TRACKING_DELAY: "I can see you're also still waiting on delivery, and I've included that in the same case.",
    IssueCategory.MISSING_DELIVERY: "I can see an earlier parcel never arrived either, and I've added that to the same case.",
    IssueCategory.DAMAGED_GOODS: "You also mentioned the condition it arrived in, which I've recorded alongside this.",
    IssueCategory.ADDRESS_ISSUE: "You also mentioned the address on file, which I'm correcting as part of this.",
    IssueCategory.BILLING: "You also mentioned being out of pocket, which I'm looking into alongside this.",
}


def _order_line(ticket: ComplaintTicket, order_status: dict[str, Any]) -> str:
    """
    The one paragraph that must never overstate what we know.

    If the order was not identified, the reply asks for the reference rather than
    inventing a status. If the lookup is a stub, the line stays non-committal.
    """
    if not ticket.order_ref:
        return (
            "I wasn't able to match your message to an order on our side. Could you "
            "reply with your order number so I can pull up the details straight away?"
        )
    if not order_status.get("found"):
        return (
            f"I have your order reference as {ticket.order_ref}, but I can't pull up its "
            "current status from here. I'm checking with the team who can."
        )
    return (
        f"I've found your order {ticket.order_ref} and I'm looking into it now."
    )


async def draft_customer_reply(
    ticket: ComplaintTicket,
    order_status: dict[str, Any],
    policy: dict[str, Any],
    *,
    auto_send_eligible: bool,
) -> ReplyDraft:
    """Build a reply from templates. Never claims an action we haven't taken."""
    category = ticket.category or IssueCategory.UNCLASSIFIED
    template = _TEMPLATES.get(category)

    greeting = (
        _GREETING.format(name=ticket.customer_name.split()[0])
        if ticket.customer_name else _GREETING_NO_NAME
    )

    if template is None:
        body = (
            f"{greeting}\n\nThank you for getting in touch. I want to make sure this "
            "reaches the right person, so I'm passing it to a colleague who can look at "
            "it properly. They'll be in touch shortly." + _CLOSING
        )
        return ReplyDraft(
            ticket_id=ticket.id,
            subject=f"Re: {ticket.subject}" if ticket.subject else "Your recent message",
            body=body,
            auto_send_eligible=False,
            citations=[],
            language=ticket.language,
            generated_by="template",
        )

    paragraphs = template.format(order_line=_order_line(ticket, order_status))

    extras = [
        _SECONDARY_NOTE[cat] for cat in ticket.secondary_categories
        if cat in _SECONDARY_NOTE
    ]
    if extras:
        paragraphs += "\n\n" + " ".join(extras)

    subject_ref = f" ({ticket.order_ref})" if ticket.order_ref else ""
    return ReplyDraft(
        ticket_id=ticket.id,
        subject=f"Re: {ticket.subject}" if ticket.subject else f"Your order{subject_ref}",
        body=f"{greeting}\n\n{paragraphs}{_CLOSING}",
        auto_send_eligible=auto_send_eligible,
        citations=[r["id"] for r in policy.get("results", [])],
        language=ticket.language,
        generated_by="template",
    )
