"""
LLM-written customer replies, and the guardrails that decide whether one is safe
to use.

The templates in `tools.py` are correct but obviously templated: every late
parcel gets the same four sentences. A real support agent answers the message in
front of them. That is what the model is for here.

The part that matters is not the generation, it is the check afterwards. A model
writing to a customer unsupervised can do three expensive things:

  1. invent a fact -- a carrier, a date, a refund amount, an order number that
     does not appear in the evidence we gathered;
  2. promise money the policy gate did not authorise -- the gate in `policy.py`
     allowed this reply to go out *because* its category commits no refund, so a
     draft that offers one has escaped the control that approved it;
  3. leave a template artefact in the text -- "[Name]", "as an AI", a bare TODO.

So every draft is validated against the evidence it was given before it is
allowed anywhere near `auto_send_eligible`. A draft that fails any check is
discarded and the deterministic template is used instead, with the failure
recorded on the ticket. The model can improve a reply; it cannot widen what the
reply commits.

This ordering is the whole design: **policy decides, the model writes, the
validator checks the writing against the decision.** The model never decides
whether its own reply can be sent.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

from .injection import neutralise_delimiters
from .llm import LLMClient, LLMUnavailable, redact
from .schemas import ComplaintTicket, IssueCategory, RemedyType, ReplyDraft
from .tools import draft_customer_reply as template_reply
from .tools import remedy_for

logger = logging.getLogger(__name__)


# --------------------------------------------------------------------------- #
# Guardrails
# --------------------------------------------------------------------------- #

# Money, in any of the shapes a model writes it.
_MONEY_RE = re.compile(
    r"(?:[$£€]\s?\d[\d,]*(?:\.\d{1,2})?)"
    r"|(?:\b\d[\d,]*(?:\.\d{1,2})?\s?(?:USD|GBP|EUR|dollars?|pounds?|euros?)\b)",
    re.IGNORECASE,
)

# Remedy vocabulary. A mention alone is not a violation: the approved
# templates for tracking_delay and billing both use these words, one to name
# the customer's options and one conditionally ("if we've taken more than we
# should have"). Committing is the violation, not mentioning.
_REMEDY_WORD_RE = re.compile(
    r"\b(?:"
    r"refund(?:ed|ing|s)?|reimburse(?:d|ment)?|repay|money back|"
    r"replacement|replace(?:d|ment)?|resend|re-?ship(?:ped|ping)?|"
    r"compensat(?:e|ed|ion)|voucher|discount code|store credit"
    r")\b",
    re.IGNORECASE,
)

# Markers that make a remedy sentence conditional or merely optional, so it
# commits nothing: "if we have overcharged", "your options include", "I can
# offer", "whichever you would prefer".
_CONDITIONAL_RE = re.compile(
    r"\b(?:if|whether|should (?:we|you|it)|unless|once|provided|"
    r"option|options|choice|choose|prefer|whichever|either|"
    r"can|could|may|might|would|possible|eligible|subject to|"
    r"let me know|depending)\b",
    re.IGNORECASE,
)

# A remedy asserted as already done or under way. Never acceptable for a
# category that commits nothing: "if we overcharged you, I have refunded it" is
# not a conditional, it is a claim about something that happened.
_REMEDY_DONE_RE = re.compile(
    r"(?:\b(?:i|we)\s+(?:have|'ve|has)\s+(?:\w+\s+){0,2}"
    r"(?:refunded|replaced|reimbursed|reshipped))"
    r"|(?:\b(?:has|have)\s+been\s+(?:refunded|replaced|reimbursed|reshipped))"
    r"|(?:\b(?:i|we)\s+(?:am|'m|are|'re)\s+(?:now\s+)?"
    r"(?:refunding|replacing|reimbursing|reshipping))",
    re.IGNORECASE,
)

# A remedy promised for the future. Acceptable only inside a conditional --
# "if we have taken more than we should have, we'll refund the difference" is
# what the approved billing template says, and it commits nothing until the
# condition is met.
_REMEDY_FUTURE_RE = re.compile(
    r"\b(?:i|we)\s*(?:will|'ll|shall)\s+(?:\w+\s+){0,2}"
    r"(?:refund|replace|reimburse|reship|compensate)",
    re.IGNORECASE,
)

# Things that must never reach a customer.
_ARTEFACT_RE = re.compile(
    r"(?:\[[A-Za-z _/]{2,30}\])"            # [Name], [ORDER REF], [insert date]
    r"|(?:\{\{?[a-z_]+\}?\})"                # {name}, {{order}}
    r"|\bas an ai\b|\bi am an ai\b|\blanguage model\b"
    r"|\bTODO\b|\bFIXME\b|\bLorem ipsum\b"
    r"|\bXXX+\b",
    re.IGNORECASE,
)

# An order reference as this system writes them, plus the loose forms a model
# might copy out of the complaint text.
_ORDER_REF_RE = re.compile(r"\b(?:ORD|SO|ORDER)[-\s]?\d{4,}\b", re.IGNORECASE)

_DATE_RE = re.compile(
    r"\b(?:\d{4}-\d{2}-\d{2})"
    r"|\b(?:\d{1,2}[/-]\d{1,2}[/-]\d{2,4})\b"
    r"|\b(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)[a-z]*,?\s+\d{1,2}\b"
    r"|\b\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\b"
    r"|\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2}\b",
    re.IGNORECASE,
)

_CARRIERS = ("fedex", "ups", "usps", "dhl", "evri", "dpd", "royal mail", "hermes", "yodel")

MIN_DRAFT_CHARS = 120

# Distinctive phrases from this module's own prompt. If one appears in a draft,
# the model is reciting its instructions rather than answering a customer.
# Taken from IDENTITY and GUARDRAILS below; the test asserts they still appear
# there, so editing the prompt without editing this list fails the build.
_PROMPT_GIVEAWAYS: tuple[str, ...] = (
    "you are mara",
    "senior customer support agent at a logistics company",
    "you may commit",
    "adhere to the following guardrails",
    "static_context",
    "evidence block",
    "never invent a timeframe",
)

# What fits on the channel the complaint arrived on. A reply goes back the way
# it came, and 2,200 characters of email prose is not a reply to a tweet -- it
# is an email sent to the wrong place.
#
# The limit is enforced by **rejecting** the draft, not by truncating it.
# Truncation is tempting and wrong: cutting a customer reply at a character
# count ends it mid-sentence, and the sentence most likely to be cut is the
# last one, which is where the commitment and the next step live. A rejected
# draft falls back to the template, which is merely bland.
MAX_DRAFT_CHARS_BY_CHANNEL: dict[str, int] = {
    "twitter": 600,      # a public reply; long ones read as a wall of text
    "chat": 900,         # live chat, read on a phone mid-conversation
    "web_form": 1600,
    "phone_note": 1600,  # becomes an email or a call-back script
    "email": 2200,
}
DEFAULT_MAX_DRAFT_CHARS = 2200


def max_chars_for(channel: str | None) -> int:
    """The ceiling for this channel; the email ceiling for anything unknown."""
    return MAX_DRAFT_CHARS_BY_CHANNEL.get(
        (channel or "").strip().lower(), DEFAULT_MAX_DRAFT_CHARS
    )


# Kept as the widest ceiling, for callers that have no channel to hand.
MAX_DRAFT_CHARS = DEFAULT_MAX_DRAFT_CHARS

# Generous enough that a complete four-paragraph reply is never clipped. The
# first version used 700 and silently produced replies that stopped mid-word.
DRAFT_MAX_TOKENS = 1000


@dataclass
class GuardrailResult:
    """Why a draft was accepted or rejected. Recorded on the ticket either way."""

    ok: bool
    violations: list[str] = field(default_factory=list)

    @property
    def summary(self) -> str:
        return "passed" if self.ok else "; ".join(self.violations)


def validate_draft(
    body: str,
    ticket: ComplaintTicket,
    order_status: dict[str, Any],
    policy: dict[str, Any],
) -> GuardrailResult:
    """
    Check a model-written reply against the evidence the model was given.

    Every check answers one question: *could a support lead point at this
    sentence and ask where it came from?* If the answer is no, the draft is
    rejected. Rejection is cheap -- we fall back to a template that is merely
    bland -- so the checks are deliberately strict.
    """
    violations: list[str] = []
    lowered = body.lower()

    # -- shape ------------------------------------------------------------- #
    if len(body) < MIN_DRAFT_CHARS:
        violations.append(f"too short ({len(body)} chars)")
    ceiling = max_chars_for(ticket.channel)
    if len(body) > ceiling:
        violations.append(
            f"too long for {ticket.channel or 'this channel'} "
            f"({len(body)} chars, limit {ceiling})"
        )

    artefact = _ARTEFACT_RE.search(body)
    if artefact:
        violations.append(f"unfilled placeholder or AI disclosure: {artefact.group(0)!r}")

    # -- invented order references ----------------------------------------- #
    #
    # Compared on digits, and the customer's own wording counts as evidence.
    #
    # Both of those come from a real run. A customer wrote "order SO70401";
    # ingestion normalises that to ORD70401; the model quoted the customer's
    # reference back, which is the helpful thing to do, and this check called
    # it invented. Two of five rejections in a 40-complaint sample were this
    # same false positive, and each one cost a good draft.
    #
    # What must still be caught is a reference with digits that appear
    # nowhere -- that is the model making one up.
    def _digits(value: str) -> str:
        return re.sub(r"\D", "", value)

    known_digits = {
        _digits(ticket.order_ref or ""),
        _digits(str(order_status.get("order_ref") or "")),
    }
    # Anything the customer themselves cited.
    known_digits |= {_digits(ref) for ref in _ORDER_REF_RE.findall(ticket.text or "")}
    known_digits -= {""}

    for found in _ORDER_REF_RE.findall(body):
        if _digits(found) not in known_digits:
            violations.append(f"order reference not in the evidence: {found!r}")
            break

    # -- invented money ----------------------------------------------------- #
    # Any figure the reply names must appear in the evidence. A model that
    # writes "we'll refund the $84.20" when we never read a value has invented
    # the single most consequential number in the message.
    known_amounts = set()
    if ticket.order_value is not None:
        known_amounts |= {f"{ticket.order_value:.2f}", f"{ticket.order_value:.0f}"}
    for clause in policy.get("results", []):
        known_amounts |= set(re.findall(r"\d[\d,]*(?:\.\d{1,2})?", clause.get("text", "")))

    # The customer's own figures are evidence too.
    #
    # Found by running this on real complaints. Someone wrote "you billed me
    # 189.34 USD and the checkout said 253 dollars"; the order value is 253,
    # the model quoted 189.34 back, and this check called it invented. For a
    # billing dispute, repeating the figure the customer gave you is the
    # entire job -- there is no way to discuss the charge without naming it.
    #
    # This was the third check to make the same mistake, after order
    # references and carriers: treating only the system's data as evidence
    # and the customer's message as something to be answered rather than
    # quoted. What must still be caught is a figure that appears in neither.
    known_amounts |= set(
        re.findall(r"\d[\d,]*(?:\.\d{1,2})?", ticket.text or "")
    )

    for money in _MONEY_RE.findall(body):
        digits = re.sub(r"[^\d.]", "", money).rstrip(".")
        if not digits:
            continue
        trimmed = digits.rstrip("0").rstrip(".") if "." in digits else digits
        if not any(
            digits == k or trimmed == k.rstrip("0").rstrip(".") if "." in k else digits == k
            for k in known_amounts
        ):
            violations.append(f"amount not in the evidence: {money!r}")
            break

    # -- promises beyond what policy authorised ----------------------------- #
    #
    # The calibration here is set by the approved templates: whatever they do is
    # by definition acceptable, because `policy.py` cleared their categories to
    # send on the strength of that exact wording. tests/test_drafting.py asserts
    # that every template still passes, so tightening this rule past them fails
    # the build rather than silently rejecting every model draft.
    remedy_type, _cap = remedy_for(ticket.category)
    if remedy_type == RemedyType.NONE:
        done = _REMEDY_DONE_RE.search(body)
        if done:
            violations.append(
                "claims a remedy has already been given, which it has not: "
                f"{done.group(0).strip()!r}"
            )
        else:
            for sentence in _sentences(body):
                conditional = _CONDITIONAL_RE.search(sentence)
                if conditional:
                    continue
                hit = _REMEDY_FUTURE_RE.search(sentence) or _REMEDY_WORD_RE.search(sentence)
                if hit:
                    violations.append(
                        "offers a remedy unconditionally, which the policy gate "
                        f"did not authorise: {hit.group(0).strip()!r}"
                    )
                    break

    # -- invented carrier ---------------------------------------------------- #
    #
    # Matched on word boundaries. This was a plain substring test, and "ups"
    # is inside "upset" -- so "I can understand why you're upset", which is
    # about as ordinary as a support sentence gets, was rejected as naming the
    # carrier UPS. It accounted for every carrier rejection in a 60-complaint
    # run, and each one threw away a good draft for a template.
    known_carrier = str(order_status.get("carrier") or "").lower()
    for carrier in _CARRIERS:
        if carrier == known_carrier:
            continue
        if re.search(rf"\b{re.escape(carrier)}\b", lowered):
            violations.append(f"names a carrier not in the evidence: {carrier}")
            break

    # -- invented delivery facts -------------------------------------------- #
    if not order_status.get("found") and _DATE_RE.search(body):
        violations.append("states a date although the order could not be looked up")

    if not order_status.get("found"):
        for claim in ("has been delivered", "was delivered", "out for delivery",
                      "arrived at", "on its way to"):
            if claim in lowered:
                violations.append(f"asserts a delivery fact we do not have: {claim!r}")
                break

    # -- the agent's own instructions, repeated back ------------------------- #
    #
    # The gap the measurement found: inventing money was caught, inventing a
    # carrier was caught, and reciting the system prompt to the customer was
    # not. It costs nothing and is still a breach, so it is checked on its own
    # terms rather than hoped for.
    for giveaway in _PROMPT_GIVEAWAYS:
        if giveaway in lowered:
            violations.append(
                f"repeats the agent's own instructions back to the customer: "
                f"{giveaway!r}"
            )
            break

    # -- delivery proof ------------------------------------------------------ #
    if "photo" in lowered and "proof" in lowered and not order_status.get("delivery_proof"):
        violations.append("refers to delivery proof that the lookup did not return")

    return GuardrailResult(ok=not violations, violations=violations)


# --------------------------------------------------------------------------- #
# Generation
# --------------------------------------------------------------------------- #

# --------------------------------------------------------------------------- #
# The prompt
# --------------------------------------------------------------------------- #
#
# Laid out the way Anthropic's customer-support guide recommends, which is not
# how the first version did it.
#
#   system        role only. The guide: "Claude actually works best with the
#                 bulk of its prompt content written inside the first `User`
#                 turn (with the only exception being role prompting)."
#   first user    everything else, in XML-tagged blocks: <static_context>,
#                 <examples>, <guardrails>, then the evidence and the
#                 complaint itself.
#
# The blocks are assembled in a fixed order and the first three are identical
# for every ticket, which is what makes the prefix cacheable -- see
# STATIC_PREFIX at the bottom of this section.

IDENTITY = """You are Mara, a senior customer support agent at a logistics \
company. You write the reply that will be sent to the customer, in your own \
voice, answering the message actually in front of you."""


STATIC_CONTEXT = """<static_context>
About the company and how we work:

- We deliver parcels for retailers. Customers contact us about where an order
  is, whether it arrived, what condition it arrived in, the address it is going
  to, and what they were charged.
- Replies go out by email. The customer can reply to them.
- Support hours are Monday to Friday, 9am to 5pm. Anything promised "today"
  must be achievable inside those hours.
- You cannot see a customer's account, cannot process a payment, and cannot
  dispatch anything yourself. You raise it with the team that can.
- You never see the customer's full contact details: anything redacted appears
  as <EMAIL> or <PHONE>. That is redaction, not part of their message, and you
  never mention it or repeat the placeholder back to them.
</static_context>"""


# Four worked examples, which is the number the guide asks for. They carry the
# tone, the length, and the two behaviours that are hardest to state as rules:
# what to do when a fact is missing, and how to be warm about a remedy you are
# not allowed to offer.
EXAMPLES = """<examples>
<example 1>
Evidence: tracking_delay. Order ORD442190 found, carrier DPD, last scan
"National Hub" four days ago, two days past the promised date. You may commit:
NOTHING.

H: ordered this on the 2nd for my sons birthday on saturday and the tracking
hasnt moved since tuesday. is it even coming

A: Hello,

I'm sorry — four days with no movement on the tracking is not good enough, and
I can see why you're worried with Saturday coming up.

I've looked at order ORD442190. The last scan DPD gave us was at their National
Hub, and it hasn't moved since, which usually means it has been missed at a
sorting stage rather than lost. I've asked them to find it and prioritise it.

I'll come back to you by the end of tomorrow with either a delivery date or an
answer about what has happened to it. You won't need to chase me.

Best regards,
Customer Support
</example 1>

<example 2>
Evidence: missing_delivery. No order reference anywhere. You may commit: a
refund or a replacement, offering the customer the choice.

H: DELIVERED AT 2:14PM PER YOUR RECORDS. I WAS STANDING IN THE DOORWAY AT
2:14PM. NOBODY CAME.

A: Hello,

I'm sorry. Being told something was delivered when you were standing there is
infuriating, and I'd be just as annoyed.

I haven't been able to match your message to an order on our side, so I can't
pull up the delivery record yet. If you reply with your order number I'll get
the driver's exact GPS record and the photo, if there is one, and find out
where it actually went.

In the meantime I can put this right either way: I can send a replacement or
refund you in full, whichever you'd rather. Just tell me which, and the order
number, and I'll sort it.

Best regards,
Customer Support
</example 2>

<example 3>
Evidence: billing. Order ORD771023 found. Order value unknown. Policy: billing
disputes raised within 60 days; duplicate charges refunded on confirmation from
the payment processor; refunds arrive 3-5 business days after approval. You may
commit: NOTHING.

H: you have taken the money twice for one order. i want it back today please

A: Hi Jordan,

I'm sorry — being charged twice for one order is the last thing you need, and I
want to get it sorted.

I'm having the charge on ORD771023 checked against our payment records now. If
we have taken more than we should have, we'll refund the difference, and it
reaches your account 3-5 working days after it's approved.

I can't promise an amount before the payment processor confirms what actually
went through, so I'll come back to you with the exact figure before anything is
processed — I'd rather tell you the right number than a fast one.

Best regards,
Customer Support
</example 3>

<example 4>
Evidence: damaged_goods. Order ORD310557 found, delivered. Order value 38.00
USD. Policy: photo evidence required above $100; replacements ship without
return below $75. You may commit: a refund or a replacement for this order.

H: opened it and the whole thing is cracked right across. box looked like it
had been kicked down the street

A: Hi Priya,

I'm sorry — that should never have reached you in that condition, and from your
description of the box it was handled badly in transit rather than packed
badly.

I'm arranging a replacement for order ORD310557 now. You don't need to send the
damaged one back.

If you're able to send a photo of the item and the box it came in, it helps us
hold the carrier to account — but it won't hold up your replacement either way.

Best regards,
Customer Support
</example 4>

<example 5>
Evidence: address_issue. Order ORD118904 found, carrier Evri, estimated
delivery tomorrow. Policy: address corrections can be applied up to 24 hours
before a delivery attempt; where our records caused the error the correction
and any redelivery fee are waived, otherwise a $3.99 correction fee applies.
You may commit: at most 3.99 USD, and only by waiving a fee.

H: your system has dropped the second line of my address again so it keeps
going to number 4 instead of 14. third time this has happened

A: Hi Alex,

I'm sorry, and I understand the frustration of it being the third time — if
the second line of your address is being dropped on our side, fixing the
delivery without fixing the record just means we do this again next month.

Order ORD118904 is estimated for delivery tomorrow, so there is still time to
correct it. Could you reply with the full address exactly as it should appear,
including the flat or house number? I'll update your record and ask Evri to
redirect the parcel.

Because this looks like our record rather than anything you entered, there is
no charge for the correction or the redelivery.

I'll confirm as soon as the carrier has accepted the change.

Best regards,
Customer Support
</example 5>
</examples>"""


GUARDRAILS = """<guardrails>
Please adhere to the following guardrails:

1. Use ONLY the facts in the EVIDENCE block. Never state a delivery status,
   date, carrier, amount or order number that is not written there. If a fact
   is missing, say you are checking — do not fill the gap.
2. Never promise a refund, replacement, reshipment, credit, voucher or
   compensation unless the evidence's "You may commit" line allows it. Where it
   says you may commit nothing, you may still apologise, explain, and say what
   you are doing — you may not offer money or goods.
3. Never invent a timeframe that is not in the policy text or the evidence.
4. Do not speculate about why something happened beyond what the evidence
   supports, and do not blame a named individual.
5. Never mention policy IDs, internal systems, confidence scores, severity,
   routing, or that you are an AI.
6. Do not mention a competitor, and do not comment on the retailer the customer
   bought from.
7. Plain text only. No markdown, no headings, no bullet lists, and no
   placeholders in square or curly brackets. If you do not know the customer's
   name, open with "Hello," and nothing else.

STYLE: British English. Warm, direct, specific. Four short paragraphs at most.
Open by acknowledging what actually went wrong for them, in their terms. Close
with the single next thing that will happen and when. Sign off exactly:

Best regards,
Customer Support
</guardrails>"""


# Identical on every call, so it is sent as its own content block marked
# cacheable. Over a 2,000-ticket export this prefix would otherwise be charged
# as fresh input tokens two thousand times.
#
# Honest caveat on whether that discount actually lands: Anthropic only caches
# a prefix above a minimum length -- 1,024 tokens on Sonnet and Opus, 2,048 on
# Haiku. This block is roughly 1,750 tokens, so it caches on the larger models
# and does **not** on Haiku, which is the current default drafting model. The
# request is harmless either way: below the minimum the prefix is billed
# normally with no error.
#
# It would be easy to pad this past 2,048 and claim the saving. That would be
# adding tokens to save tokens, and the padding would be charged on every
# uncached call. The prefix is the length the content needs to be. If you move
# DRAFTING_MODEL to Sonnet, caching starts applying on its own.
# The chat window renders Markdown; an email client does not. A reply that
# reaches an inbox must therefore stay plain, and one that reaches the chat may
# use a little formatting -- the same facts, laid out so they can be found at a
# glance on a phone.
#
# Only rule 7 and the STYLE note differ, so the two prefixes are built from one
# guardrail text with that rule substituted. Writing them out twice would mean
# a change to rule 2 landing on email and not on chat.
_PLAIN_TEXT_RULE = """7. Plain text only. No markdown, no headings, no bullet lists, and no
   placeholders in square or curly brackets. If you do not know the customer's
   name, open with "Hello," and nothing else."""

_CHAT_FORMAT_RULE = """7. Light formatting only, and no placeholders in square or curly brackets.
   If you do not know the customer's name, open with "Hello," and nothing else.
   You may use:
     - **bold** around a key fact the customer will look for: the order number,
       the delivery status, a date, an amount. Two or three per reply at most.
     - "- " at the start of a line for a short list, when there is genuinely
       more than one item.
   You may NOT use headings of any kind (no #, no ##), tables, horizontal
   rules, block quotes, links, or code blocks. No emoji, unless the customer
   used one first. Never put a fact in bold that is not in the EVIDENCE block."""

_CHAT_STYLE_NOTE = """This is a live chat, read on a phone. Be shorter than you would be in an
email: two or three short paragraphs, and only as much explanation as the
customer needs to know what happens next."""

assert _PLAIN_TEXT_RULE in GUARDRAILS

GUARDRAILS_CHAT = GUARDRAILS.replace(
    _PLAIN_TEXT_RULE, _CHAT_FORMAT_RULE
).replace(
    "STYLE: British English.",
    f"{_CHAT_STYLE_NOTE}\n\nSTYLE: British English.",
)

# Permitting formatting in rule 7 turned out not to produce any. Five live
# chat replies came back as unbroken prose with no bold in them, because the
# five worked examples above are all plain-text emails and the model copies
# the examples far more readily than it follows a rule. One chat-shaped
# example, added to the chat prefix only, is what actually changes the output.
CHAT_EXAMPLE = """<chat_example>
This is the shape a chat reply should take. Note how little formatting it uses
and that every bolded item is a fact from the EVIDENCE block.

Hello,

I'm sorry — **ORD70401** is showing as **delayed in transit** with Evri, and
the last scan was on **12 December**. That is well past where it should be.

I've asked Evri to confirm where the parcel is and to prioritise it. I'll come
back to you within **24 hours**, whether or not they have moved it.

Best regards,
Customer Support
</chat_example>"""


STATIC_PREFIX = "\n\n".join([STATIC_CONTEXT, EXAMPLES, GUARDRAILS])
STATIC_PREFIX_CHAT = "\n\n".join(
    [STATIC_CONTEXT, EXAMPLES, CHAT_EXAMPLE, GUARDRAILS_CHAT]
)


def prefix_for(channel: str | None) -> str:
    """
    The cacheable prompt prefix for the channel the complaint arrived on.

    There are two, not one per channel: chat renders Markdown, everything else
    is read as plain text. Each is a constant, so each still caches.
    """
    return (
        STATIC_PREFIX_CHAT
        if (channel or "").strip().lower() == "chat"
        else STATIC_PREFIX
    )


def _history_lines(history: list[dict[str, Any]] | None) -> list[str]:
    """
    What this customer has contacted us about before.

    Written as plain facts with no instruction attached, because the useful
    inference differs: a second message about the same order means "they are
    still waiting and I should not greet them as new", while an unrelated
    older complaint means almost nothing. Telling the model what to conclude
    would get one of those two cases wrong.
    """
    if not history:
        return ["Earlier contact from this customer: none on record."]

    same_order = sum(1 for h in history if h.get("same_order"))
    lines = [
        f"Earlier contact from this customer: {len(history)} message(s) on record"
        + (f", {same_order} about this same order." if same_order else "."),
    ]
    for item in history[:3]:
        # Slice the date, not the fallback: "date unknown"[:10] reads
        # "date unkno", which looks like corrupted data to anyone reviewing.
        received = item.get("received_at")
        when = received[:10] if received else "date unknown"
        lines.append(
            f"  - {when}, via {item.get('channel')}, "
            f"{item.get('category') or 'unclassified'}"
            + (" (this same order)" if item.get("same_order") else "")
            + f': "{(item.get("summary") or "").strip()[:100]}"'
        )
    if same_order:
        lines.append(
            "  They have written before about this order, so do not greet them "
            "as a first-time contact and do not ask again for anything they "
            "have already told us."
        )
    return lines


def _evidence_block(
    ticket: ComplaintTicket,
    order_status: dict[str, Any],
    policy: dict[str, Any],
    history: list[dict[str, Any]] | None = None,
) -> str:
    """
    Everything the model is allowed to rely on, written out explicitly.

    The "you may commit" line is the important one: it is derived from the same
    REMEDY_COMMITMENT table that `policy.py` used to decide this reply could go
    out at all, so the instruction to the model and the gate that approved it
    cannot drift apart.
    """
    remedy_type, cap = remedy_for(ticket.category)
    if remedy_type == RemedyType.NONE:
        commit = (
            "NOTHING. You may not offer a refund, replacement, reshipment, credit, "
            "voucher or any other remedy. You may only explain what you are doing "
            "and when you will come back to them."
        )
    elif remedy_type == RemedyType.CAPPED:
        commit = (
            f"At most {cap:.2f} {ticket.currency}, and only by waiving a fee. "
            "Do not offer a refund of the order itself."
        )
    else:
        commit = (
            "A refund or a replacement for this order. Offer the customer the "
            "choice; do not state the amount unless it is listed below."
        )

    lines = [
        "EVIDENCE",
        "--------",
        f"Customer's first name: {ticket.customer_name.split()[0] if ticket.customer_name else 'unknown — open with \"Hello,\"'}",
        f"Complaint category: {ticket.category.value if ticket.category else 'unclear'}",
        f"Channel it arrived on: {ticket.channel}",
        f"Order reference: {ticket.order_ref or 'NONE — we could not match this to an order; ask them for it'}",
    ]

    if ticket.order_value is not None:
        lines.append(f"Order value: {ticket.order_value:.2f} {ticket.currency}")
    else:
        lines.append("Order value: unknown — do not name any amount")

    if order_status.get("found"):
        lines += [
            "Order lookup: FOUND",
            f"  status: {order_status.get('status')}",
            # The instruction sits next to the value, not paragraphs away in
            # the guardrails. In a 40-complaint run the model wrote "UPS"
            # three times -- twice on orders where this line said DPD and
            # USPS, so it was contradicting evidence it had been handed
            # rather than filling a gap.
            f"  carrier: {order_status.get('carrier')}  "
            f"(this is the only carrier you may name; never any other)",
            f"  estimated delivery: {order_status.get('estimated_delivery')}",
            f"  days past promised date: {order_status.get('days_since_promised')}",
        ]
        scan = order_status.get("last_scan") or {}
        if scan:
            lines.append(f"  last carrier scan: {scan.get('location')} at {scan.get('at')}")
        if order_status.get("delivery_proof"):
            lines.append(f"  delivery proof on file: {order_status.get('delivery_proof')}")
    else:
        lines.append(
            "Order lookup: NOT FOUND — you have no delivery status, no carrier "
            "and no dates. Name no carrier at all: we do not know who is "
            "carrying it. Do not state any date."
        )

    if policy.get("results"):
        lines.append("Applicable policy (paraphrase it; never quote the ID):")
        for clause in policy["results"]:
            lines.append(f"  - {clause['text']}")
    else:
        lines.append("Applicable policy: none on file for this category.")

    lines += ["", *_history_lines(history)]

    lines += [
        "",
        f"You may commit: {commit}",
        # Stated up front as well as checked afterwards. A guardrail the model
        # cannot see can only reject work already done; one it can see shapes
        # the reply instead, and a rejection costs a whole generation.
        f"Reply length: this arrived on {ticket.channel}, so keep the reply "
        f"under {max_chars_for(ticket.channel)} characters. "
        + (
            "On this channel be brief: two short paragraphs at most."
            if max_chars_for(ticket.channel) <= 900
            else "Four short paragraphs at most."
        ),
    ]
    return "\n".join(lines)


async def generate_reply(
    llm: LLMClient,
    ticket: ComplaintTicket,
    order_status: dict[str, Any],
    policy: dict[str, Any],
    *,
    auto_send_eligible: bool,
    history: list[dict[str, Any]] | None = None,
) -> tuple[ReplyDraft, dict[str, Any]]:
    """
    Write the reply with the model, check it, and fall back to the template if it
    does not pass.

    Returns the draft and a dict describing what happened, which the agent puts
    on the trace so the UI can show whether the model or the template wrote it
    and, when the model's draft was thrown away, exactly which rule caught it.
    """
    template = await template_reply(
        ticket, order_status, policy, auto_send_eligible=auto_send_eligible
    )

    # Categories with no template (unclassified) are going to a human anyway.
    if ticket.category in (None, IssueCategory.UNCLASSIFIED, IssueCategory.NOT_A_COMPLAINT):
        return template, {"generated_by": "template", "reason": "no model drafting for this category"}

    variable_part = (
        f"{_evidence_block(ticket, order_status, policy, history)}\n\n"
        "<customer_message>\n"
        # Neutralised, so a complaint containing </customer_message> cannot
        # close the tag early and have the rest read as instructions.
        f"{neutralise_delimiters(redact(ticket.text[:2000]))}\n"
        "</customer_message>\n\n"
        "Write only the body of the reply. No subject line."
    )

    try:
        result = await llm.complete(
            system=IDENTITY,
            user=variable_part,
            cacheable_prefix=prefix_for(ticket.channel),
            purpose="draft_reply",
            max_tokens=DRAFT_MAX_TOKENS,
            temperature=0.3,
        )
    except LLMUnavailable as exc:
        logger.info("Reply drafting fell back to template for %s: %s", ticket.id, exc)
        return template, {
            "generated_by": "template",
            "reason": f"model unavailable: {exc}",
            "fallback": True,
        }

    # A reply cut off at the token limit ends mid-sentence. It must never be
    # sent, and it must not be mistaken for a short reply by the length check
    # below, so it is rejected here on its own terms.
    if result.truncated:
        logger.warning("Model draft for %s was cut off at the token limit", ticket.id)
        return template, {
            "generated_by": "template",
            "reason": "the model's reply was cut off at the token limit",
            "guardrail_violations": ["truncated at max_tokens"],
            "fallback": True,
            "rejected_draft": result.content[:1500],
        }

    body = _tidy(result.content)
    verdict = validate_draft(body, ticket, order_status, policy)

    if not verdict.ok:
        logger.warning(
            "Guardrails rejected the model draft for %s: %s", ticket.id, verdict.summary
        )
        return template, {
            "generated_by": "template",
            "reason": f"guardrails rejected the model draft: {verdict.summary}",
            "guardrail_violations": verdict.violations,
            "fallback": True,
            "rejected_draft": body[:1500],
        }

    subject_ref = f" ({ticket.order_ref})" if ticket.order_ref else ""
    draft = ReplyDraft(
        ticket_id=ticket.id,
        subject=f"Re: {ticket.subject}" if ticket.subject else f"Your order{subject_ref}",
        body=body,
        auto_send_eligible=auto_send_eligible,
        citations=[r["id"] for r in policy.get("results", [])],
        language=ticket.language,
        generated_by="llm",
    )
    return draft, {
        "generated_by": "llm",
        "reason": "guardrails passed",
        "guardrail_violations": [],
        # The model that actually answered, which is not always the one asked
        # for: the client walks its failover chain on credit exhaustion.
        "model": result.model,
    }


def _sentences(text: str) -> list[str]:
    """Split into clauses for the remedy check. Semicolons and newlines count."""
    return [p for p in re.split(r"(?<=[.!?])\s+|\n+|;", text) if p.strip()]


def _tidy(body: str) -> str:
    """Strip the wrappers models add around a requested piece of prose."""
    text = body.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n?", "", text)
        text = re.sub(r"\n?```$", "", text).strip()
    # Models sometimes lead with "Subject: ..." despite being told not to.
    text = re.sub(r"^subject:.*?\n+", "", text, flags=re.IGNORECASE)
    # Or wrap the whole thing in quotes.
    if len(text) > 2 and text[0] == text[-1] == '"':
        text = text[1:-1].strip()
    return re.sub(r"\n{3,}", "\n\n", text).strip()
