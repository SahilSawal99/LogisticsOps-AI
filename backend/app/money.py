"""
Comparing an amount against a limit, when they may not be in the same currency.

The thresholds in LOG-001 are in INR. The complaint export is in USD, and a
real inbox carries several currencies — the generator produces a
`mixed_currencies` defect for exactly that reason. So every comparison between
an order value and a limit is a currency question before it is a numeric one.

**This module will not guess a rate.** There is no rates provider configured,
and inventing one would mean inventing the number that decides whether a
refund reaches a human. A comparison it cannot make returns `UNKNOWN`, and
`policy.py` treats `UNKNOWN` the way it treats an unreadable amount: as
unbounded, never as small.

That is the whole design. An unconvertible currency produces a handover, not a
guess.
"""

from __future__ import annotations

import logging
from enum import Enum

logger = logging.getLogger(__name__)


class Comparison(str, Enum):
    """The answer to "is this amount above the limit?"."""

    BELOW = "below"
    ABOVE = "above"
    # Not "equal amounts": "we cannot put these two numbers in the same unit".
    UNKNOWN = "unknown"


# Rates are deliberately absent. A rate belongs to a moment, and a stale one
# silently moves the threshold that decides whether a machine refunds someone
# unsupervised. The only pair here is the identity.
#
# To support a currency, add a rate from a real source with the date it was
# taken, or better, give the provider a `value_in_operating_currency` field so
# no conversion is needed at all.
_RATES: dict[tuple[str, str], float] = {}


def normalise(currency: str | None) -> str:
    return (currency or "").strip().upper()


def convert(amount: float, *, frm: str, to: str) -> float | None:
    """
    `amount` expressed in `to`, or None when no rate is known.

    None is the honest answer and the common one. Callers must handle it;
    there is no fallback that is safe to invent.
    """
    frm, to = normalise(frm), normalise(to)
    if not frm or not to:
        return None
    if frm == to:
        return amount
    rate = _RATES.get((frm, to))
    if rate is None:
        return None
    return amount * rate


def compare_to_limit(
    amount: float | None,
    currency: str | None,
    limit: float,
    limit_currency: str,
) -> Comparison:
    """
    Where `amount` sits against `limit`, both named with their currency.

    An unreadable amount and an unconvertible currency both give UNKNOWN,
    because they mean the same thing to the caller: this comparison cannot be
    made, so do not act on it.
    """
    if amount is None:
        return Comparison.UNKNOWN

    converted = convert(amount, frm=currency or "", to=limit_currency)
    if converted is None:
        logger.info(
            "No rate from %s to %s; the limit comparison is unknown and the "
            "ticket will go to a person.",
            normalise(currency) or "?", normalise(limit_currency),
        )
        return Comparison.UNKNOWN

    return Comparison.ABOVE if converted > limit else Comparison.BELOW


def describe(amount: float | None, currency: str | None) -> str:
    """An amount as it should appear to a person, or an honest absence."""
    if amount is None:
        return "an amount we could not read"
    code = normalise(currency) or "?"
    return f"{amount:,.2f} {code}"
