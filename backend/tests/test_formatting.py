"""
What normalisation is allowed to do, and the one thing it must never do.

The second half of this file is the part that matters. `normalise_reply` runs
after the evidence validator has approved the text, so it is the last code to
touch a reply before a customer reads it. If it could alter a number, an order
reference or a date, it would be a way for a wrong fact to reach the customer
through an approved reply.
"""

from __future__ import annotations

import re

import pytest

from app.formatting import looks_unformatted, normalise_reply


# --- headings become bold, keeping their words ------------------------- #

@pytest.mark.parametrize(
    "raw,expected",
    [
        ("### Here is what I found", "**Here is what I found**"),
        ("# One", "**One**"),
        ("###### Six", "**Six**"),
        ("## Trailing hashes ##", "**Trailing hashes**"),
        ("  ### Indented three", "**Indented three**"),
    ],
)
def test_headings_become_bold(raw: str, expected: str) -> None:
    assert normalise_reply(raw) == expected


def test_heading_mid_text_is_converted_in_place() -> None:
    out = normalise_reply("Hello,\n\n## What I found\n\nYour parcel is out.")
    assert out == "Hello,\n\n**What I found**\n\nYour parcel is out."
    assert "##" not in out


def test_setext_heading_becomes_bold() -> None:
    assert normalise_reply("What I found\n===========\n\nText.") == (
        "**What I found**\n\nText."
    )


def test_hash_inside_a_sentence_is_left_alone() -> None:
    # Not a heading: a heading marker starts a line.
    assert normalise_reply("Your ref is #4481.") == "Your ref is #4481."


# --- emphasis -------------------------------------------------------- #

def test_balanced_bold_survives_untouched() -> None:
    text = "Order **ORD70401** is **out for delivery**."
    assert normalise_reply(text) == text


def test_unbalanced_bold_loses_the_marker_and_keeps_the_words() -> None:
    out = normalise_reply("Your order **ORD70401 is on its way.")
    assert "**" not in out
    assert "ORD70401 is on its way." in out


def test_unbalanced_bold_keeps_the_completed_pair() -> None:
    out = normalise_reply("**Order ORD70401** is late and **we are sorry")
    assert out.count("**") == 2
    assert "**Order ORD70401**" in out
    assert "we are sorry" in out


def test_empty_bold_is_removed() -> None:
    assert normalise_reply("Nothing **** here.") == "Nothing here."


# --- lists ------------------------------------------------------------ #

def test_star_bullets_become_dashes() -> None:
    out = normalise_reply("* one\n* two")
    assert out == "- one\n- two"


def test_nested_lists_keep_their_indentation() -> None:
    out = normalise_reply("- one\n    - nested\n- two")
    assert out == "- one\n    - nested\n- two"


def test_nested_star_bullets_stay_nested() -> None:
    out = normalise_reply("* one\n    * nested")
    assert out == "- one\n    - nested"


# --- whitespace and rules --------------------------------------------- #

def test_repeated_blank_lines_collapse() -> None:
    assert normalise_reply("a\n\n\n\n\nb") == "a\n\nb"


def test_horizontal_rules_are_removed() -> None:
    out = normalise_reply("Above.\n\n---\n\nBelow.")
    assert "---" not in out
    assert "Above." in out and "Below." in out


def test_trailing_whitespace_goes() -> None:
    assert normalise_reply("line one   \nline two\t") == "line one\nline two"


@pytest.mark.parametrize("raw", ["", "   ", "\n\n\t\n"])
def test_empty_text_gives_empty_text(raw: str) -> None:
    assert normalise_reply(raw) == ""


def test_normalisation_is_idempotent() -> None:
    raw = "### Title\n\n* a\n* b\n\n\n\nTrailing **bold"
    once = normalise_reply(raw)
    assert normalise_reply(once) == once


# --- the rule that matters: facts are never touched -------------------- #

FACTS = [
    "ORD70401",
    "SO-118904",
    "ORDER 4481",
    "£42.99",
    "$1,204.50",
    "189.34 USD",
    "17 December 2026",
    "2026-12-17",
    "14/03/2026",
    "Tuesday, 3 March",
    "tracking 1Z999AA10123456784",
    "0.00",
]


@pytest.mark.parametrize("fact", FACTS)
@pytest.mark.parametrize(
    "template",
    [
        "Your order {fact} is on its way.",
        "### Update\n\nYour order {fact} is on its way.",
        "- Order: {fact}\n- Status: out for delivery",
        "**{fact}**",
        "Your order **{fact} is on its way.",
        "* {fact}\n\n\n* again {fact}",
    ],
)
def test_facts_survive_normalisation(fact: str, template: str) -> None:
    out = normalise_reply(template.format(fact=fact))
    assert fact in out, f"{fact!r} was altered by normalisation: {out!r}"


@pytest.mark.parametrize("fact", FACTS)
def test_every_digit_survives_in_order(fact: str) -> None:
    """
    Stronger than substring presence: the digits of the whole reply, in order,
    are the same before and after. A normaliser that dropped a digit, reordered
    two or rounded an amount would fail this even if the fact still appeared
    somewhere.
    """
    raw = f"## Your order\n\nWe have **{fact}** showing as delayed.\n\n\n* {fact}"
    digits = lambda s: re.sub(r"\D", "", s)  # noqa: E731
    assert digits(normalise_reply(raw)) == digits(raw)


def test_no_word_is_added_or_removed() -> None:
    raw = "### Delivery update\n\nOrder **ORD70401** arrives **tomorrow**.\n* Carrier: Evri"
    before = re.findall(r"[A-Za-z]+", raw)
    after = re.findall(r"[A-Za-z]+", normalise_reply(raw))
    assert before == after


def test_bold_inside_inline_code_is_not_rebalanced() -> None:
    text = "Use `**literal**` here."
    assert normalise_reply(text) == text


# --- the detector ------------------------------------------------------ #

@pytest.mark.parametrize(
    "raw,flagged",
    [
        ("### Title", True),
        ("---", True),
        ("Open **bold", True),
        ("| a |\n|---|\n| b |", True),
        ("Plain **bold** prose.", False),
        ("", False),
    ],
)
def test_looks_unformatted(raw: str, flagged: bool) -> None:
    assert looks_unformatted(raw) is flagged


def test_a_normalised_reply_no_longer_looks_unformatted() -> None:
    raw = "### Title\n\n---\n\nOpen **bold"
    assert looks_unformatted(raw)
    assert not looks_unformatted(normalise_reply(raw))
