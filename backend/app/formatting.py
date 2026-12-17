"""
Tidying the shape of a reply, never its substance.

The model is asked for simple formatting — short paragraphs, `**bold**` for a
key fact, `-` bullets — and mostly obliges. When it does not, the customer
sees the markers: `### Here's what I found`, a stray `**` left open halfway
through a sentence, three blank lines where one belongs.

This module fixes the shape. The rule it lives under:

> **It must never change a fact, a number, an ID, a date or an amount.**

Everything here is therefore a transformation of *markers*. There is no
rewriting, no summarising, no rounding and no substitution of words — a
heading becomes bold text with the same words, an unbalanced marker is
removed and the text it wrapped is kept. `test_formatting.py` asserts that a
corpus of order references, dates and amounts survives normalisation byte for
byte.

**Ordering matters and is not an accident.** The evidence validator in
`drafting.py` runs on the model's raw output, before anything here touches
it. If normalisation ran first, a claim could change shape between being
checked and being sent — the check would be of a different string than the
one the customer reads. So: validate, then normalise, then return.
"""

from __future__ import annotations

import re

# `### Title` -> `**Title**`. The words are kept exactly; only the marker
# changes. Any level of heading, because the model picks its own.
_HEADING = re.compile(r"^[ \t]{0,3}(#{1,6})[ \t]+(.+?)[ \t]*#*[ \t]*$", re.MULTILINE)

# A setext heading: a line of === or --- directly under text. Rare from a
# model but legal Markdown, and it would render as a heading we did not want.
_SETEXT = re.compile(r"^([^\n]+)\n[ \t]{0,3}(?:=|-){3,}[ \t]*$", re.MULTILINE)

# A horizontal rule on its own line.
_RULE = re.compile(r"^[ \t]{0,3}(?:\*{3,}|-{3,}|_{3,})[ \t]*$", re.MULTILINE)

# Bullets written with * or +, normalised to -. Keeps indentation, so nested
# lists stay nested.
_BULLET = re.compile(r"^([ \t]*)[*+][ \t]+", re.MULTILINE)

# Three or more newlines collapse to a paragraph break.
_BLANK_RUN = re.compile(r"\n{3,}")

# Trailing spaces, which otherwise become Markdown hard breaks.
_TRAILING_WS = re.compile(r"[ \t]+$", re.MULTILINE)


def _balance_emphasis(text: str) -> str:
    """
    Remove `**` markers that have no partner.

    An odd count means one marker is unpaired, and leaving it in shows a
    literal `**` to the customer. The unpaired one is the **last**: a model
    that opens bold and forgets to close it is far more common than the
    reverse, and dropping the last marker keeps every completed pair intact.

    The wrapped words are always kept. Only the marker goes.
    """
    # Count real emphasis markers, ignoring bold inside inline code.
    parts = re.split(r"(`[^`]*`)", text)
    out = []
    for part in parts:
        if part.startswith("`") and part.endswith("`") and len(part) >= 2:
            out.append(part)       # code span: leave alone entirely
            continue
        if part.count("**") % 2 == 1:
            # Drop the final marker, wherever it is.
            head, _, tail = part.rpartition("**")
            part = head + tail
        out.append(part)
    return "".join(out)


def normalise_reply(text: str) -> str:
    """
    A reply in the house style: short paragraphs, sparing bold, `-` bullets.

    Idempotent — running it twice gives the same result as running it once,
    which matters because a reply may be normalised on the way out and again
    when it is replayed from history.
    """
    if not text or not text.strip():
        return ""

    # Setext headings first: once the underline is gone the line is ordinary
    # text, and the ATX pass below would not have matched it anyway.
    out = _SETEXT.sub(lambda m: f"**{m.group(1).strip()}**", text)

    # `## What I found` -> `**What I found**`. Same words.
    out = _HEADING.sub(lambda m: f"**{m.group(2).strip()}**", out)

    # Rules carry no information; they are decoration the ticket excludes.
    out = _RULE.sub("", out)

    out = _BULLET.sub(r"\1- ", out)
    out = _balance_emphasis(out)

    # An empty bold marker can survive the steps above, and renders as
    # nothing wrapped in nothing.
    out = out.replace("****", "")

    # Removing a marker can leave two spaces where there was one. Interior runs
    # only: leading whitespace is a list's indentation and has to stay, or a
    # nested bullet stops being nested.
    out = re.sub(r"(?<=\S)[ \t]{2,}(?=\S)", " ", out)

    out = _TRAILING_WS.sub("", out)
    out = _BLANK_RUN.sub("\n\n", out)
    return out.strip()


def looks_unformatted(text: str) -> bool:
    """
    Whether a reply still carries markers the house style excludes.

    For tests and for logging a model that keeps reaching for headings; not
    used to reject anything, because the fix is to normalise, not to discard
    a reply that is otherwise correct.
    """
    if not text:
        return False
    return bool(
        _HEADING.search(text)
        or _RULE.search(text)
        or text.count("**") % 2 == 1
        or "|---" in text
    )
