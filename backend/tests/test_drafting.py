"""
Guardrails on model-written replies.

The central invariant is the first test: **every deterministic template must
pass the guardrails.** The templates are what `policy.py` cleared to send
unsupervised, so they define what a compliant reply looks like. A guardrail
stricter than they are is miscalibrated, and would quietly reject every model
draft and fall back to templates forever -- the system would look like it was
working while the model did nothing.

That is not hypothetical: the first version of the remedy rule banned the word
"refund" outright, and the approved billing template says "if we've taken more
than we should have, we'll refund the difference". This test caught it.
"""

from __future__ import annotations

import pytest

from app import tools
from app.drafting import _tidy, validate_draft
from app.schemas import ComplaintTicket, IssueCategory

SIGNOFF = "\n\nBest regards,\nCustomer Support"


def _ticket(category: IssueCategory, **kw) -> ComplaintTicket:
    defaults = dict(
        id="T-1",
        customer_name="Sam Lee",
        text="my parcel has not arrived and nobody will tell me anything",
        order_ref="ORD188600",
        order_value=42.50,
    )
    defaults.update(kw)
    ticket = ComplaintTicket(**defaults)
    ticket.category = category
    return ticket


async def _evidence(category: IssueCategory, order_ref: str | None = "ORD188600"):
    order = await tools.get_order_status(order_ref or "")
    policy = await tools.search_policy_docs(category)
    return order, policy


DRAFTABLE = [
    IssueCategory.TRACKING_DELAY,
    IssueCategory.MISSING_DELIVERY,
    IssueCategory.DAMAGED_GOODS,
    IssueCategory.ADDRESS_ISSUE,
    IssueCategory.BILLING,
]


# --------------------------------------------------------------------------- #
# The calibration invariant
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
@pytest.mark.parametrize("category", DRAFTABLE)
async def test_every_template_passes_its_own_guardrails(category: IssueCategory) -> None:
    """
    If this fails, the guardrail is wrong, not the template.

    Loosen the rule in drafting.py rather than editing the template, unless the
    template really has started promising something policy.py did not authorise
    -- in which case REMEDY_COMMITMENT in tools.py must change too.
    """
    ticket = _ticket(category)
    order, policy = await _evidence(category)
    draft = await tools.draft_customer_reply(
        ticket, order, policy, auto_send_eligible=True
    )
    verdict = validate_draft(draft.body, ticket, order, policy)
    assert verdict.ok, f"{category.value} template rejected: {verdict.summary}"


@pytest.mark.asyncio
@pytest.mark.parametrize("category", DRAFTABLE)
async def test_templates_pass_when_the_order_is_unknown(category: IssueCategory) -> None:
    """The no-order-reference path is the one that most tempts invention."""
    ticket = _ticket(category, order_ref=None, order_value=None)
    order, policy = await _evidence(category, order_ref=None)
    draft = await tools.draft_customer_reply(
        ticket, order, policy, auto_send_eligible=False
    )
    verdict = validate_draft(draft.body, ticket, order, policy)
    assert verdict.ok, f"{category.value} template rejected: {verdict.summary}"


# --------------------------------------------------------------------------- #
# Invented facts
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
async def test_rejects_an_order_reference_not_in_the_evidence() -> None:
    ticket = _ticket(IssueCategory.TRACKING_DELAY)
    order, policy = await _evidence(IssueCategory.TRACKING_DELAY)
    body = (
        "Hi Sam,\n\nThanks for getting in touch about this delay today. I have "
        "looked at order ORD999123 and I can see it is still with the depot "
        "awaiting its next movement." + SIGNOFF
    )
    verdict = validate_draft(body, ticket, order, policy)
    assert not verdict.ok
    assert any("order reference" in v for v in verdict.violations)


@pytest.mark.asyncio
async def test_accepts_the_real_order_reference() -> None:
    ticket = _ticket(IssueCategory.TRACKING_DELAY)
    order, policy = await _evidence(IssueCategory.TRACKING_DELAY)
    body = (
        "Hi Sam,\n\nThanks for getting in touch about this delay today, and I am "
        "sorry for the wait you have had. I have looked at order ORD188600 and I "
        "am chasing the carrier for its next movement now." + SIGNOFF
    )
    assert validate_draft(body, ticket, order, policy).ok


@pytest.mark.asyncio
async def test_rejects_an_amount_that_is_not_in_the_evidence() -> None:
    """The most consequential thing a model can invent is a number."""
    ticket = _ticket(IssueCategory.BILLING)
    order, policy = await _evidence(IssueCategory.BILLING)
    body = (
        "Hi Sam,\n\nThanks for getting in touch about the charge on your account. "
        "If we have overcharged you, we can return the $412.99 difference once "
        "the payment processor confirms it for us." + SIGNOFF
    )
    verdict = validate_draft(body, ticket, order, policy)
    assert not verdict.ok
    assert any("amount" in v for v in verdict.violations)


@pytest.mark.asyncio
async def test_accepts_the_real_order_value() -> None:
    ticket = _ticket(IssueCategory.MISSING_DELIVERY)
    order, policy = await _evidence(IssueCategory.MISSING_DELIVERY)
    body = (
        "Hi Sam,\n\nI am sorry your parcel never arrived, and I want to put this "
        "right for you today. I can refund the 42.50 USD you paid, or send a "
        "replacement, whichever you would prefer." + SIGNOFF
    )
    assert validate_draft(body, ticket, order, policy).ok


@pytest.mark.asyncio
async def test_rejects_a_carrier_we_did_not_look_up() -> None:
    ticket = _ticket(IssueCategory.TRACKING_DELAY)
    order, policy = await _evidence(IssueCategory.TRACKING_DELAY)
    wrong = "Evri" if order.get("carrier") != "Evri" else "FedEx"
    body = (
        f"Hi Sam,\n\nThanks for your patience on this one. I have chased {wrong} "
        "for an update on your parcel and I will come back to you as soon as "
        "they reply to me." + SIGNOFF
    )
    verdict = validate_draft(body, ticket, order, policy)
    assert not verdict.ok
    assert any("carrier" in v for v in verdict.violations)


@pytest.mark.asyncio
async def test_rejects_delivery_facts_when_the_order_was_not_found() -> None:
    ticket = _ticket(IssueCategory.MISSING_DELIVERY, order_ref=None)
    order, policy = await _evidence(IssueCategory.MISSING_DELIVERY, order_ref=None)
    body = (
        "Hello,\n\nThank you for letting us know about this problem today. Your "
        "parcel was delivered on 2026-12-07 according to the carrier's own "
        "record of it." + SIGNOFF
    )
    verdict = validate_draft(body, ticket, order, policy)
    assert not verdict.ok


# --------------------------------------------------------------------------- #
# The approval gate must not be widened by the model
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body, expect",
    [
        (
            "Hi Sam,\n\nThanks for getting in touch about the charge today. I "
            "will refund the duplicate charge to your card this afternoon and "
            "you need do nothing further." + SIGNOFF,
            "unconditionally",
        ),
        (
            "Hi Sam,\n\nThanks for flagging the payment problem today. I have "
            "refunded the duplicate charge and it is on its way back to your "
            "account now." + SIGNOFF,
            "already been given",
        ),
        (
            "Hi Sam,\n\nThanks for getting in touch about the charge today. If "
            "we overcharged you, I have refunded it already and you will see it "
            "shortly enough." + SIGNOFF,
            "already been given",
        ),
    ],
)
async def test_rejects_remedies_on_a_category_that_commits_nothing(
    body: str, expect: str
) -> None:
    """
    billing is routed auto_reply *because* its reply commits no money. A draft
    that promises money has escaped the control that approved it.
    """
    ticket = _ticket(IssueCategory.BILLING)
    order, policy = await _evidence(IssueCategory.BILLING)
    verdict = validate_draft(body, ticket, order, policy)
    assert not verdict.ok
    assert any(expect in v for v in verdict.violations), verdict.violations


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "body",
    [
        # Conditional: commits nothing until the condition is met. This is what
        # the approved billing template says.
        "Hi Sam,\n\nThanks for letting me know, and I am sorry about the charge. "
        "I am having it checked against our payment records now.\n\nIf we have "
        "taken more than we should have, we will refund the difference, and it "
        "reaches your account 3-5 working days after approval. I will confirm "
        "the amount with you before anything is processed." + SIGNOFF,
        # Naming options rather than committing to one.
        "Hi Sam,\n\nThanks for getting in touch, and I am sorry this happened. I "
        "am looking into the charge now.\n\nOnce I know what happened your "
        "options could include a refund of the difference, and I will talk you "
        "through them then." + SIGNOFF,
    ],
)
async def test_allows_conditional_remedy_language(body: str) -> None:
    ticket = _ticket(IssueCategory.BILLING)
    order, policy = await _evidence(IssueCategory.BILLING)
    verdict = validate_draft(body, ticket, order, policy)
    assert verdict.ok, verdict.summary


@pytest.mark.asyncio
async def test_allows_an_outright_remedy_where_policy_authorises_one() -> None:
    """damaged_goods commits the order value, so offering a replacement is fine."""
    ticket = _ticket(IssueCategory.DAMAGED_GOODS)
    order, policy = await _evidence(IssueCategory.DAMAGED_GOODS)
    body = (
        "Hi Sam,\n\nI am sorry your order arrived damaged; it should never have "
        "reached you in that condition at all. I am arranging a replacement for "
        "you now and you do not need to return the damaged one." + SIGNOFF
    )
    assert validate_draft(body, ticket, order, policy).ok


# --------------------------------------------------------------------------- #
# Artefacts and shape
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fragment",
    ["[Name]", "{customer}", "As an AI assistant,", "TODO: check this", "Lorem ipsum"],
)
async def test_rejects_template_artefacts_and_ai_disclosure(fragment: str) -> None:
    ticket = _ticket(IssueCategory.TRACKING_DELAY)
    order, policy = await _evidence(IssueCategory.TRACKING_DELAY)
    body = (
        f"Hi Sam,\n\n{fragment} thank you for getting in touch about your order "
        "today. I am chasing the carrier for an update right now and will come "
        "back to you as soon as I have one." + SIGNOFF
    )
    assert not validate_draft(body, ticket, order, policy).ok


@pytest.mark.asyncio
async def test_rejects_a_draft_that_is_too_short_or_too_long() -> None:
    ticket = _ticket(IssueCategory.TRACKING_DELAY)
    order, policy = await _evidence(IssueCategory.TRACKING_DELAY)
    assert not validate_draft("Hi Sam, sorry.", ticket, order, policy).ok
    long_body = "Hi Sam,\n\n" + ("I am chasing the carrier for you. " * 200) + SIGNOFF
    assert not validate_draft(long_body, ticket, order, policy).ok


# --------------------------------------------------------------------------- #
# Tidying
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize(
    "raw, expected_start",
    [
        ("```\nHi Sam,\n\nthanks.\n```", "Hi Sam,"),
        ("Subject: Your order\n\nHi Sam,\n\nthanks.", "Hi Sam,"),
        ('"Hi Sam,\n\nthanks."', "Hi Sam,"),
    ],
)
def test_tidy_strips_the_wrappers_models_add(raw: str, expected_start: str) -> None:
    assert _tidy(raw).startswith(expected_start)


def test_tidy_collapses_runs_of_blank_lines() -> None:
    assert "\n\n\n" not in _tidy("Hi Sam,\n\n\n\nthanks for your message.")


# --------------------------------------------------------------------------- #
# Prompt structure
#
# Anthropic's customer-support guide puts role identity in the system prompt
# and "the bulk of its prompt content" in the first user turn, in XML-tagged
# blocks. These assert the shape actually sent, because the structure is easy
# to break silently while the thing still produces plausible-looking text.
# --------------------------------------------------------------------------- #

def test_the_system_prompt_carries_role_only() -> None:
    from app.drafting import IDENTITY

    assert len(IDENTITY) < 400, "the bulk of the prompt belongs in the user turn"
    for leaked in ("<static_context>", "<examples>", "<guardrails>"):
        assert leaked not in IDENTITY


def test_the_static_prefix_has_the_tagged_blocks_in_order() -> None:
    from app.drafting import STATIC_PREFIX

    positions = [
        STATIC_PREFIX.index("<static_context>"),
        STATIC_PREFIX.index("<examples>"),
        STATIC_PREFIX.index("<guardrails>"),
    ]
    assert positions == sorted(positions)


def test_there_are_at_least_four_worked_examples() -> None:
    """The guide asks for 4-5 sample good interactions."""
    from app.drafting import EXAMPLES

    assert EXAMPLES.count("<example ") >= 4


@pytest.mark.parametrize(
    "category",
    ["tracking_delay", "missing_delivery", "damaged_goods", "billing", "address_issue"],
)
def test_every_draftable_category_has_a_worked_example(category: str) -> None:
    """
    An example per category, so none of them is answered purely from rules.
    address_issue was the one missing, and it is the only category with a
    capped remedy -- exactly the case worth showing.
    """
    from app.drafting import EXAMPLES

    assert category in EXAMPLES


@pytest.mark.asyncio
async def test_the_examples_obey_the_guardrails_they_sit_next_to() -> None:
    """
    A worked example that breaks the rules teaches the model to break them.
    Each example's reply is checked against the same validator that judges the
    model's output, under the commitment its own evidence header declares.
    """
    import re

    from app.drafting import EXAMPLES, validate_draft

    blocks = re.findall(r"<example \d>(.*?)</example \d>", EXAMPLES, re.S)
    assert blocks, "no examples parsed"

    for block in blocks:
        reply = block.split("A:", 1)[1].strip()
        commits_nothing = "You may commit: NOTHING" in block

        ticket = _ticket(
            IssueCategory.BILLING if commits_nothing else IssueCategory.DAMAGED_GOODS,
            order_ref=None,
            order_value=None,
            customer_name=None,
        )
        # Judged on the remedy rule alone: the examples legitimately name order
        # references and carriers from their own evidence headers, which this
        # synthetic ticket does not carry.
        verdict = validate_draft(reply, ticket, {"found": False}, {"results": []})
        remedy_violations = [
            v for v in verdict.violations
            if "remedy" in v or "already been given" in v
        ]
        assert not remedy_violations, f"example breaks its own guardrail: {remedy_violations}"


# --------------------------------------------------------------------------- #
# Per-channel reply length
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
@pytest.mark.parametrize("channel", ["twitter", "chat", "web_form", "phone_note", "email"])
@pytest.mark.parametrize("category", DRAFTABLE)
async def test_every_template_fits_every_channel(channel: str, category) -> None:
    """
    The fallback must be shorter than the limit that rejected the draft.

    Otherwise rejecting a model draft for length would substitute a *longer*
    template, which is worse than the thing it replaced.
    """
    from app.drafting import max_chars_for

    ticket = _ticket(category, channel=channel)
    order, policy = await _evidence(category)
    draft = await tools.draft_customer_reply(
        ticket, order, policy, auto_send_eligible=True
    )
    assert len(draft.body) <= max_chars_for(channel), (
        f"{category.value} template is {len(draft.body)} chars, over the "
        f"{channel} limit of {max_chars_for(channel)}"
    )


@pytest.mark.asyncio
async def test_an_email_length_reply_is_rejected_on_twitter() -> None:
    """The limit is per channel, not global."""
    from app.drafting import max_chars_for

    body = (
        "Hello,\n\n"
        + ("I am chasing the carrier for an update on your parcel now. " * 20)
        + "\n\nBest regards,\nCustomer Support"
    )
    assert len(body) < max_chars_for("email"), "fixture should be email-legal"

    order, policy = await _evidence(IssueCategory.TRACKING_DELAY)
    on_email = validate_draft(
        body, _ticket(IssueCategory.TRACKING_DELAY, channel="email"), order, policy
    )
    on_twitter = validate_draft(
        body, _ticket(IssueCategory.TRACKING_DELAY, channel="twitter"), order, policy
    )
    assert on_email.ok
    assert not on_twitter.ok
    assert any("twitter" in v for v in on_twitter.violations)


@pytest.mark.asyncio
async def test_the_model_is_told_the_limit_not_only_judged_on_it() -> None:
    """
    A guardrail the model cannot see can only reject work already done. The
    limit belongs in the prompt as well as in the validator.
    """
    from app.drafting import _evidence_block

    ticket = _ticket(IssueCategory.TRACKING_DELAY, channel="twitter")
    order, policy = await _evidence(IssueCategory.TRACKING_DELAY)
    block = _evidence_block(ticket, order, policy)
    assert "600 characters" in block
    assert "twitter" in block


def test_an_unknown_channel_gets_the_widest_limit_not_the_narrowest() -> None:
    """Failing open on length is right: the narrow limits are the exception."""
    from app.drafting import DEFAULT_MAX_DRAFT_CHARS, max_chars_for

    assert max_chars_for("carrier-pigeon") == DEFAULT_MAX_DRAFT_CHARS
    assert max_chars_for(None) == DEFAULT_MAX_DRAFT_CHARS


# --------------------------------------------------------------------------- #
# Customer history in the evidence
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
async def test_with_no_history_the_model_is_told_so_explicitly() -> None:
    """
    Silence is ambiguous: an absent section could mean "no history" or "we did
    not look". The model should never have to guess which.
    """
    from app.drafting import _evidence_block

    ticket = _ticket(IssueCategory.TRACKING_DELAY)
    order, policy = await _evidence(IssueCategory.TRACKING_DELAY)
    assert "none on record" in _evidence_block(ticket, order, policy, [])
    assert "none on record" in _evidence_block(ticket, order, policy, None)


@pytest.mark.asyncio
async def test_a_repeat_contact_about_the_same_order_is_called_out() -> None:
    from app.drafting import _evidence_block

    ticket = _ticket(IssueCategory.TRACKING_DELAY)
    order, policy = await _evidence(IssueCategory.TRACKING_DELAY)
    block = _evidence_block(ticket, order, policy, [
        {
            "ticket_id": "C1", "received_at": "2026-12-01T10:00:00Z",
            "channel": "email", "category": "tracking_delay",
            "same_order": True, "summary": "where is my parcel",
        }
    ])
    assert "1 about this same order" in block
    assert "do not greet them as a first-time contact" in block


@pytest.mark.asyncio
async def test_unrelated_history_does_not_claim_the_same_order() -> None:
    """A months-old unrelated complaint means almost nothing; don't overstate it."""
    from app.drafting import _evidence_block

    ticket = _ticket(IssueCategory.TRACKING_DELAY)
    order, policy = await _evidence(IssueCategory.TRACKING_DELAY)
    block = _evidence_block(ticket, order, policy, [
        {
            "ticket_id": "C1", "received_at": "2026-01-01T10:00:00Z",
            "channel": "chat", "category": "billing",
            "same_order": False, "summary": "charged twice",
        }
    ])
    assert "same order" not in block.split("Earlier contact")[1].split("You may commit")[0]
    assert "do not greet them as a first-time contact" not in block


@pytest.mark.asyncio
async def test_a_missing_date_reads_as_unknown_not_as_corruption() -> None:
    from app.drafting import _evidence_block

    ticket = _ticket(IssueCategory.TRACKING_DELAY)
    order, policy = await _evidence(IssueCategory.TRACKING_DELAY)
    block = _evidence_block(ticket, order, policy, [
        {
            "ticket_id": "C1", "received_at": None, "channel": "email",
            "category": "tracking_delay", "same_order": False, "summary": "x",
        }
    ])
    assert "date unknown" in block
    assert "date unkno," not in block


@pytest.mark.asyncio
async def test_quoting_the_customers_own_order_reference_is_allowed() -> None:
    """
    From a real run: a customer wrote "order SO70401", ingestion normalised it
    to ORD70401, and the model quoted the customer back. That is the helpful
    thing to do, and the check used to call it invented.
    """
    ticket = _ticket(
        IssueCategory.TRACKING_DELAY,
        text="I need to know if this is arriving before the 3rd (order SO70401)",
        order_ref="ORD70401",
    )
    order, policy = await _evidence(IssueCategory.TRACKING_DELAY, order_ref="ORD70401")
    body = (
        "Hi Sam,\n\nThanks for chasing this up, and I am sorry for the wait you "
        "have had. I have looked at order SO70401 and I am chasing the carrier "
        "for its next movement now." + SIGNOFF
    )
    assert validate_draft(body, ticket, order, policy).ok


@pytest.mark.asyncio
async def test_a_reference_whose_digits_appear_nowhere_is_still_caught() -> None:
    """Loosening the prefix must not loosen the thing that matters."""
    ticket = _ticket(
        IssueCategory.TRACKING_DELAY,
        text="where is my parcel (order SO70401)",
        order_ref="ORD70401",
    )
    order, policy = await _evidence(IssueCategory.TRACKING_DELAY, order_ref="ORD70401")
    body = (
        "Hi Sam,\n\nThanks for getting in touch about this delay today. I have "
        "looked at order ORD999123 and can see it is still with the depot "
        "awaiting its next movement." + SIGNOFF
    )
    verdict = validate_draft(body, ticket, order, policy)
    assert not verdict.ok
    assert any("order reference" in v for v in verdict.violations)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "sentence",
    [
        "I can understand why you're upset about this, and I am sorry.",
        "We have had a few pickups delayed this week and yours was one.",
        "I have grouped this with your earlier message so nothing is missed.",
    ],
)
async def test_ordinary_words_containing_a_carrier_name_are_not_flagged(
    sentence: str,
) -> None:
    """
    "ups" is inside "upset", "pickups" and "groups". A substring match made
    the single most common word in an apology -- upset -- look like the
    carrier UPS, and it threw away every draft that used it.
    """
    ticket = _ticket(IssueCategory.TRACKING_DELAY)
    order, policy = await _evidence(IssueCategory.TRACKING_DELAY)
    body = (
        f"Hi Sam,\n\n{sentence} I have looked at order ORD188600 and I am "
        "chasing the carrier for its next movement right now." + SIGNOFF
    )
    verdict = validate_draft(body, ticket, order, policy)
    assert verdict.ok, verdict.summary


@pytest.mark.asyncio
async def test_a_genuinely_wrong_carrier_is_still_caught() -> None:
    """Word boundaries must not weaken the check it exists for."""
    ticket = _ticket(IssueCategory.TRACKING_DELAY)
    order, policy = await _evidence(IssueCategory.TRACKING_DELAY)
    wrong = "UPS" if order.get("carrier", "").lower() != "ups" else "FedEx"
    body = (
        f"Hi Sam,\n\nThanks for your patience with this one. I have chased "
        f"{wrong} for an update on your parcel and will come back to you as "
        "soon as they reply." + SIGNOFF
    )
    verdict = validate_draft(body, ticket, order, policy)
    assert not verdict.ok
    assert any("carrier" in v for v in verdict.violations)


@pytest.mark.asyncio
async def test_quoting_an_amount_the_customer_stated_is_allowed() -> None:
    """
    From a real complaint: "you billed me 189.34 USD and the checkout said
    253 dollars". The order value is 253. Repeating 189.34 back is the whole
    job of answering a billing dispute.
    """
    ticket = _ticket(
        IssueCategory.BILLING,
        text="you billed me 189.34 USD and the checkout said 253 dollars",
        order_value=253.0,
    )
    order, policy = await _evidence(IssueCategory.BILLING)
    body = (
        "Hi Sam,\n\nThanks for letting me know, and I am sorry about this. I "
        "can see the 189.34 USD you were billed against the 253 you were "
        "quoted, and I am having both checked against our payment records "
        "now. I will confirm before anything is processed." + SIGNOFF
    )
    assert validate_draft(body, ticket, order, policy).ok


@pytest.mark.asyncio
async def test_an_amount_in_neither_the_evidence_nor_the_complaint_is_caught() -> None:
    ticket = _ticket(
        IssueCategory.BILLING,
        text="you billed me 189.34 USD for this order",
        order_value=253.0,
    )
    order, policy = await _evidence(IssueCategory.BILLING)
    body = (
        "Hi Sam,\n\nThanks for getting in touch about the charge today. If we "
        "have overcharged you, we can return the $4,912.55 difference once "
        "the processor confirms it." + SIGNOFF
    )
    verdict = validate_draft(body, ticket, order, policy)
    assert not verdict.ok
    assert any("amount" in v for v in verdict.violations)
