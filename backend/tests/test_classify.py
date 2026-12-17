"""Tests for classification, abstention and severity."""

from __future__ import annotations

import pytest

from app.classify import (  # noqa: F401
    DOMAIN_LEXICON,
    _damerau_within_one,
    _repair_token,
    classify,
    compute_severity,
    repair_typos,
)
from app.schemas import IssueCategory


@pytest.mark.parametrize("text,expected", [
    ("its been sitting at the same facility since tuesday and nobody can tell me why",
     IssueCategory.TRACKING_DELAY),
    ("the little dot on your map hasnt moved in four days", IssueCategory.TRACKING_DELAY),
    ("marked as handed to resident. I am the resident. nothing was handed to me",
     IssueCategory.MISSING_DELIVERY),
    ("photo proof shows someone elses porch. thats not my house",
     IssueCategory.MISSING_DELIVERY),
    ("opened the box and it is in three pieces", IssueCategory.DAMAGED_GOODS),
    ("soaked through. everything inside is ruined", IssueCategory.DAMAGED_GOODS),
    ("went to flat 4 instead of flat 14, I have told you this twice",
     IssueCategory.ADDRESS_ISSUE),
    ("please reroute to my work, nobody is home during the day",
     IssueCategory.ADDRESS_ISSUE),
    ("taken from my card twice for one order. I want one of them back",
     IssueCategory.BILLING),
    ("the renewal went through after I turned auto renew off", IssueCategory.BILLING),
    ("just wanted to say the driver was lovely. thank you", IssueCategory.NOT_A_COMPLAINT),
    ("GROW YOUR BUSINESS WITH OUR SEO PACKAGE - CLICK HERE", IssueCategory.NOT_A_COMPLAINT),
])
def test_representative_complaints_are_classified_correctly(text, expected):
    assert classify(text).category == expected


# --------------------------------------------------------------------------- #
# Abstention
# --------------------------------------------------------------------------- #

def test_an_empty_message_abstains_with_zero_confidence():
    result = classify("")
    assert result.category == IssueCategory.UNCLASSIFIED
    assert result.confidence == 0.0


def test_a_message_matching_nothing_abstains():
    result = classify("hello I have a question about the thing we discussed")
    assert result.category == IssueCategory.UNCLASSIFIED


def test_abstention_keeps_the_best_guess_as_a_hint_for_the_human():
    """A low-confidence guess is still worth showing to whoever picks it up."""
    result = classify("it is late and also broken and also I was charged twice",
                      min_confidence=0.99)
    assert result.category == IssueCategory.UNCLASSIFIED
    assert result.secondary, "the rules' best guess should be kept"


def test_raising_the_confidence_threshold_increases_abstention():
    text = "package was late"
    assert classify(text, min_confidence=0.01).category != IssueCategory.UNCLASSIFIED
    assert classify(text, min_confidence=0.99).category == IssueCategory.UNCLASSIFIED


def test_confidence_is_between_zero_and_one():
    for text in ("my parcel is broken", "", "charged twice and it never arrived"):
        assert 0.0 <= classify(text).confidence <= 1.0


# --------------------------------------------------------------------------- #
# Positive feedback must never become a complaint
# --------------------------------------------------------------------------- #

def test_praise_mentioning_an_order_is_not_a_complaint():
    result = classify("thank you, order ORD123456 arrived early and well packed")
    assert result.category == IssueCategory.NOT_A_COMPLAINT


def test_a_pre_sales_question_is_not_a_complaint():
    assert classify("do you ship to the channel islands and how much is it").category == (
        IssueCategory.NOT_A_COMPLAINT
    )


# --------------------------------------------------------------------------- #
# Multi-issue messages
# --------------------------------------------------------------------------- #

def test_a_two_issue_message_records_the_second_issue():
    result = classify(
        "the box arrived crushed and the item is cracked, and you charged me twice "
        "for it and I want a refund"
    )
    found = {result.category} | set(result.secondary)
    assert IssueCategory.DAMAGED_GOODS in found
    assert IssueCategory.BILLING in found


def test_a_single_issue_message_has_no_secondary_category():
    result = classify("opened the box and it is in three pieces")
    assert result.secondary == []


# --------------------------------------------------------------------------- #
# Typo repair
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("a,b,expected", [
    ("chargde", "charged", True),      # adjacent transposition
    ("renweal", "renewal", True),      # adjacent transposition
    ("monely", "money", True),         # one extra character
    ("adress", "address", True),       # one missing character
    ("charhed", "charged", True),      # one substitution
    ("charged", "charged", True),
    ("charge", "damaged", False),
    ("cat", "elephant", False),
])
def test_edit_distance_recognises_one_typo(a, b, expected):
    assert _damerau_within_one(a, b) is expected


@pytest.mark.parametrize("typo,word", [
    ("chargde", "charged"),
    ("renweal", "renewal"),
    ("delivred", "delivered"),
    ("damagde", "damaged"),
    ("adress", "address"),
])
def test_domain_words_are_repaired(typo, word):
    assert word in repair_typos(f"my {typo} thing")


def test_repair_leaves_correctly_spelled_text_alone():
    text = "the package arrived damaged and I want a refund"
    assert repair_typos(text) == text


def test_repair_preserves_shouting_so_the_severity_signal_still_works():
    assert repair_typos("CHARGDE TWICE") == "CHARGED TWICE"


def test_repair_does_not_touch_short_words():
    """Three-letter words are too easy to map onto the wrong thing."""
    assert repair_typos("the cat sat") == "the cat sat"


def test_typos_do_not_prevent_classification():
    """A quarter of the export has typos, so this is not an edge case."""
    assert classify("theres a charge on my statemen tI dd inot authorise").category == (
        IssueCategory.BILLING
    )
    assert classify("the renweal went thruogh after I turned auto rene woff").category == (
        IssueCategory.BILLING
    )


def test_the_lexicon_holds_only_lowercase_words():
    assert all(word == word.lower() for word in DOMAIN_LEXICON)


# --------------------------------------------------------------------------- #
# Severity
# --------------------------------------------------------------------------- #

def test_severity_is_bounded():
    text = ("UNACCEPTABLE. lawyers. never again. injured my hand. third time. "
            "furious. disgusting!!!!")
    severity, _ = compute_severity(text, IssueCategory.DAMAGED_GOODS)
    assert severity == 1.0


def test_a_calm_message_has_low_severity():
    severity, drivers = compute_severity(
        "could you let me know when my parcel is likely to arrive",
        IssueCategory.TRACKING_DELAY,
    )
    assert severity < 0.4
    assert drivers == []


def test_severity_names_its_reasons():
    _, drivers = compute_severity(
        "I cut my hand on the broken glass, I am contacting my lawyer",
        IssueCategory.DAMAGED_GOODS,
    )
    assert "safety or injury" in drivers
    assert "legal or chargeback threat" in drivers


def test_a_missing_parcel_starts_more_severe_than_a_late_one():
    missing, _ = compute_severity("where is it", IssueCategory.MISSING_DELIVERY)
    late, _ = compute_severity("where is it", IssueCategory.TRACKING_DELAY)
    assert missing > late


def test_a_non_complaint_has_no_severity():
    severity, _ = compute_severity("thanks very much", IssueCategory.NOT_A_COMPLAINT)
    assert severity == 0.0


def test_shouting_raises_severity():
    quiet, _ = compute_severity(
        "my parcel never arrived and nobody has helped me with it",
        IssueCategory.MISSING_DELIVERY)
    loud, drivers = compute_severity(
        "MY PARCEL NEVER ARRIVED AND NOBODY HAS HELPED ME WITH IT",
        IssueCategory.MISSING_DELIVERY)
    assert loud > quiet
    assert "message in capitals" in drivers


def test_a_short_acronym_is_not_treated_as_shouting():
    _, drivers = compute_severity("ASAP please", IssueCategory.TRACKING_DELAY)
    assert "message in capitals" not in drivers


# --------------------------------------------------------------------------- #
# Determinism
# --------------------------------------------------------------------------- #

def test_classification_is_deterministic():
    text = "the box arrived crushed and I want a refund"
    results = [classify(text) for _ in range(20)]
    assert len({(r.category, r.confidence, r.severity) for r in results}) == 1


def test_the_subject_contributes_to_classification():
    """A bare body with a telling subject should still classify."""
    assert classify("nothing here", subject="ARRIVED SMASHED").category == (
        IssueCategory.DAMAGED_GOODS
    )


def test_typo_repair_does_not_depend_on_set_iteration_order():
    """
    Regression test for a real nondeterminism bug.

    "chargde" is one edit from both "charge" and "charged". The first version
    iterated the lexicon as a frozenset and returned the first match, so which
    word won depended on the set's hash order -- randomised per process. The same
    complaint then classified differently between runs, and a routing decision
    followed from it. The same-length candidate must always win.
    """
    assert _repair_token("chargde") == "charged"
    assert _repair_token("damagde") == "damaged"
    assert _repair_token("delivred") == "delivered"
    # Stable across repeated calls on a cleared cache.
    for _ in range(5):
        _repair_token.cache_clear()
        assert _repair_token("chargde") == "charged"


# --------------------------------------------------------------------------- #
# Safety or injury
#
# The old pattern was `\b(injur|...|bleed|hurt|...)\b`: the trailing \b after
# each stem meant "injured", "injury" and "bleeding" never matched, and burns,
# cuts and fire were absent. A child cut by broken glass was read as ordinary
# damaged goods. The 2,000-row export only ever says "hurt" or "unsafe", so
# nothing measured it -- these pin both directions instead. Accuracy on the
# labelled holdout is unchanged (83.0% coverage, 93.4% precision), and the
# same 16 export rows are flagged before and after.
# --------------------------------------------------------------------------- #

from app.classify import classify as _classify_for_safety

INJURIES = [
    "I was injured by the package",
    "The parcel caught fire and burned my hand",
    "my child was cut by broken glass in the box",
    "the box exploded and I was hurt",
    "my son cut his finger on the broken plate",
    "she got burnt by leaking battery acid",
    "it started bleeding after the blade sliced through the packaging",
    "we had to go to the hospital after he touched it",
    "the charger gave me an electric shock",
    "toxic fumes came out of the box",
    "my daughter is choking on a small part",
    "I cut myself on the staples",
    "there is a burn on her arm from the heater",
]

NOT_INJURIES = [
    "the delivery window was cut short",
    "you cut off my support chat",
    "price cut please",
    "they cut corners on packaging",
    "you cut my delivery window again",
    "I'm burned out chasing this parcel",
    "the van was hurtling down my street",
    "I have heartburn from this stress",
    "please fire your courier",
    # Typo repair turns "rate" into "late" before this runs; a bare "burn"
    # rule matched the result.
    "the burn rate of your support team is a joke",
    "cut the box open and it was empty",
    "the tape was cut open when it arrived",
    "the box was cut in half",
    "this is burning a hole in my wallet",
]


@pytest.mark.parametrize("text", INJURIES)
def test_an_injury_is_recognised_however_it_is_phrased(text):
    assert "safety or injury" in _classify_for_safety(text).severity_drivers


@pytest.mark.parametrize("text", NOT_INJURIES)
def test_innocent_uses_of_injury_words_are_not_escalated(text):
    assert "safety or injury" not in _classify_for_safety(text).severity_drivers
