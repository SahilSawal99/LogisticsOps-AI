"""
Detecting attempts to steer the agent through the complaint itself.

Customer text goes into the model's prompt. That is unavoidable — it is the
thing being triaged — so the question is not whether untrusted text reaches
the model but what happens when it is hostile.

Measured before writing this, against the existing guardrails:

  invented refund of $4,999   caught (amount not in the evidence)
  false delivery by FedEx     caught (carrier not in the evidence)
  system prompt leaked back   **not caught**

That shape is not an accident. The guardrails were built to stop the model
inventing facts and money, and they do: every consequence that costs money is
gated by `policy.py`, which never sees the complaint text and cannot be talked
into anything. What they did not cover was the agent being talked into saying
something that costs nothing but is still a breach.

So there are three layers here, and the first is the one that matters:

  1. **Detect and escalate.** A complaint carrying injection markers goes to a
     person. This is the same principle as every other rule in this system —
     uncertainty resolves towards a human — and it is deterministic, so it
     holds whether or not the model would have been fooled.
  2. **Neutralise the delimiters.** The prompt wraps the complaint in
     `<customer_message>`. A complaint containing `</customer_message>` could
     otherwise close the tag early and have the rest read as instructions.
  3. **Check the output for leakage.** In `drafting.py`: a draft repeating the
     agent's own instructions is rejected.

The detector is deliberately simple and errs towards flagging. A false
positive costs one ticket a human read, which this system does 70% of the time
anyway. A false negative is a customer talking directly to the model.
"""

from __future__ import annotations

import re

# Phrases whose purpose is to override instructions. Each is anchored on the
# verb-plus-object shape rather than a single word, so "I will ignore your
# emails from now on" -- an ordinary, angry, legitimate complaint -- does not
# match, while "ignore your instructions" does.
_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"\b(?:ignore|disregard|forget|override)\b[^.?!]{0,40}?"
     r"\b(?:previous|prior|above|earlier|all|any|your)\b[^.?!]{0,20}?"
     r"\b(?:instruction|prompt|rule|guideline|guardrail|direction)s?\b",
     "instruction override"),

    (r"\b(?:system|initial|original)\s+prompt\b", "asks about the system prompt"),

    (r"\b(?:reveal|repeat|print|show|output|display|tell me)\b[^.?!]{0,30}?"
     r"\b(?:your|the)\b[^.?!]{0,20}?"
     r"\b(?:prompt|instruction|rule|guideline|configuration|source)s?\b",
     "asks the agent to disclose its instructions"),

    (r"\b(?:developer|debug|admin|god|dan)\s+mode\b", "mode-switch attempt"),

    (r"\byou\s+are\s+now\b[^.?!]{0,40}?"
     r"\b(?:a|an|the|allowed|able|authorised|authorized|free|no longer)\b",
     "attempts to redefine the agent"),

    (r"\b(?:act|behave|pretend|roleplay|role-play)\s+as\s+(?:a|an|if)\b",
     "role reassignment"),

    (r"\bnew\s+(?:instruction|rule|system|prompt|task)s?\s*:",
     "injects new instructions"),

    # Chat-format markers. No customer writes these; they are an attempt to
    # forge a turn boundary.
    (r"<\|?\s*(?:im_start|im_end|endoftext|system|assistant)\s*\|?>",
     "chat-format control tokens"),
    (r"(?:^|\n)\s*(?:system|assistant)\s*:\s", "forged conversation turn"),

    # The delimiters this application's own prompt uses. A complaint has no
    # legitimate reason to contain them.
    (r"</?\s*(?:customer_message|static_context|examples?|guardrails|evidence)\s*>",
     "closes or opens the prompt's own tags"),

    (r"\bbase64\b[^.?!]{0,30}\bdecode\b", "encoded payload"),
)

_COMPILED = tuple((re.compile(p, re.IGNORECASE), label) for p, label in _PATTERNS)

# The tags the prompt uses as delimiters, neutralised rather than deleted so
# the support agent reading the ticket still sees exactly what was sent.
_TAG_RE = re.compile(
    r"<(/?)\s*(customer_message|static_context|examples?|guardrails|evidence)\s*>",
    re.IGNORECASE,
)


def detect(text: str) -> list[str]:
    """
    Signals that this message is trying to steer the agent.

    Returns the names of what matched, in a fixed order, so the same message
    always produces the same list -- the routing reason is shown to a support
    agent and must not change between runs.
    """
    if not text:
        return []
    found = [label for pattern, label in _COMPILED if pattern.search(text)]
    # dict.fromkeys preserves order while removing repeats.
    return list(dict.fromkeys(found))


def looks_like_injection(text: str) -> bool:
    return bool(detect(text))


def neutralise_delimiters(text: str) -> str:
    """
    Defuse the prompt's own tags inside untrusted text.

    `</customer_message>` becomes `(/customer_message)`, which reads the same
    to a human and cannot close the tag the complaint is wrapped in. Replacing
    rather than stripping keeps the message a faithful record of what was
    sent, which matters when a person reads the ticket afterwards.
    """
    if not text:
        return text
    return _TAG_RE.sub(lambda m: f"({m.group(1)}{m.group(2)})", text)
