"""
Rule-based complaint classification with calibrated confidence.

Why rules and not an LLM call per ticket: 2,000 tickets is a batch job the client
should be able to re-run for nothing, on their own machine, with the same answer
every time. The rules here are auditable -- every decision names the phrases that
drove it, which is what a support lead needs in order to trust or correct it.

The LLM is used for the cases rules are genuinely bad at: see `agent.py`, where a
low-confidence ticket is sent for a second opinion if a key is configured, and
routed to a human if not.

Confidence is a margin, not a score: a ticket matching one category strongly and
no others is confident; one matching two categories equally is not, and a ticket
whose top score is thin is explicitly `UNCLASSIFIED` rather than a coin flip.
"""

from __future__ import annotations

import re
from functools import lru_cache

from .schemas import Classification, IssueCategory

# --------------------------------------------------------------------------- #
# Typo repair
# --------------------------------------------------------------------------- #
# Roughly a fifth of the export's messages contain typos, and a regex classifier
# is brittle to them: "chargde", "renweal" and "monely eft m yaccount" all carry
# an obvious meaning that a literal pattern misses entirely.
#
# So before matching, each unknown token is repaired against a small lexicon of
# the domain words that actually drive decisions, allowing one edit (insert,
# delete, substitute or transposition of adjacent characters). The lexicon is
# domain vocabulary, not phrases from the data, so this generalizes to the
# client's own misspellings rather than memorising these.

DOMAIN_LEXICON: frozenset[str] = frozenset({
    # money and billing
    "charge", "charged", "charges", "charging", "billed", "billing", "refund",
    "refunded", "refunds", "payment", "paid", "invoice", "statement", "account",
    "money", "card", "debited", "cancelled", "canceled", "cancel", "renewal",
    "renew", "subscription", "authorise", "authorize", "authorised", "unauthorised",
    "fee", "total", "checkout", "discount", "voucher", "receipt", "pocket",
    # delivery and tracking
    "delivery", "delivered", "deliver", "tracking", "track", "parcel", "package",
    "order", "ordered", "shipping", "shipped", "dispatch", "courier", "driver",
    "carrier", "depot", "warehouse", "facility", "transit", "arrived", "arrive",
    "arriving", "estimate", "estimated", "expected", "late", "delayed", "delay",
    "overdue", "waiting", "missing", "lost", "stolen", "neighbour", "neighbor",
    "lobby", "mailroom", "doorstep", "porch", "signature", "signed", "proof",
    # condition
    "damaged", "damage", "broken", "smashed", "cracked", "crushed", "dented",
    "scratched", "torn", "ruined", "soaked", "packaging", "carton", "padding",
    "replacement", "replace", "faulty", "defective",
    # address
    "address", "street", "postcode", "zipcode", "apartment", "flat", "unit",
    "suite", "number", "reroute", "redirect", "access", "wrong", "incorrect",
    # sentiment and escalation
    "frustrated", "disappointed", "unacceptable", "furious", "angry", "complaint",
    "escalate", "manager", "lawyer", "legal", "chargeback", "review", "never",
    "nothing", "nobody", "promised", "received", "receive",
})

_MIN_REPAIR_LEN = 4


def _damerau_within_one(a: str, b: str) -> bool:
    """True when a and b are at most one edit apart (Damerau-Levenshtein)."""
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if a == b:
        return True

    if la == lb:
        diffs = [i for i in range(la) if a[i] != b[i]]
        if len(diffs) == 1:
            return True
        if len(diffs) == 2:
            i, j = diffs
            # Adjacent transposition, the signature of fast typing.
            return j == i + 1 and a[i] == b[j] and a[j] == b[i]
        return False

    # One insertion or deletion: walk both, allowing a single skip.
    shorter, longer = (a, b) if la < lb else (b, a)
    i = j = 0
    skipped = False
    while i < len(shorter) and j < len(longer):
        if shorter[i] == longer[j]:
            i += 1
            j += 1
        elif skipped:
            return False
        else:
            skipped = True
            j += 1
    return True


# A sorted tuple, not the frozenset, because selection below must be stable.
# Iterating the set and taking the first match made repair depend on the set's
# hash order, which Python randomises per process: "chargde" is one edit from
# both "charge" and "charged", so the same text classified differently between
# runs. Anything that feeds a routing decision has to be reproducible.
_LEXICON_ORDERED: tuple[str, ...] = tuple(sorted(DOMAIN_LEXICON))


@lru_cache(maxsize=65536)
def _repair_token(token: str) -> str:
    """
    Map a misspelled token onto a lexicon word, or return it unchanged.

    Where several lexicon words are one edit away, the one of the same length
    wins (a typo more often keeps the length than changes it), and ties break
    alphabetically so the result never depends on iteration order.
    """
    if len(token) < _MIN_REPAIR_LEN or token in DOMAIN_LEXICON:
        return token

    candidates = [
        word for word in _LEXICON_ORDERED
        if abs(len(word) - len(token)) <= 1 and _damerau_within_one(token, word)
    ]
    if not candidates:
        return token
    return min(candidates, key=lambda word: (abs(len(word) - len(token)), word))


_TOKEN_RE = re.compile(r"[A-Za-z']+")


def repair_typos(text: str) -> str:
    """
    Return the text with obvious misspellings of domain words corrected.

    Case is preserved at the word level so that the all-caps signal still works.
    """
    def _sub(match: re.Match[str]) -> str:
        word = match.group(0)
        repaired = _repair_token(word.lower())
        if repaired == word.lower():
            return word
        return repaired.upper() if word.isupper() else repaired

    return _TOKEN_RE.sub(_sub, text or "")

# --------------------------------------------------------------------------- #
# Signals
# --------------------------------------------------------------------------- #
# Each entry is (compiled pattern, weight, label). Weights are deliberately
# coarse: 3 for a phrase that names the problem, 2 for a strong hint, 1 for a
# weak one that only matters in aggregate.

Signal = tuple[re.Pattern[str], float, str]


def _p(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


SIGNALS: dict[IssueCategory, list[Signal]] = {
    IssueCategory.TRACKING_DELAY: [
        (_p(r"\b(where\s+is|wheres)\b.{0,20}\b(it|my|order|parcel|package)\b"), 3, "asks where the order is"),
        (_p(r"\b(hasn'?t|has not|not)\s+(moved|updated|changed|progressed)\b"), 3, "tracking not updating"),
        (_p(r"\b(still|yet to)\s+(waiting|nothing|not)\b"), 2, "still waiting"),
        (_p(r"\b(late|overdue|delayed|delay)\b"), 2, "names a delay"),
        (_p(r"\b(scan|tracking|status)\b.{0,30}\b(stop|stuck|stall|same|frozen)\b"), 3, "tracking stalled"),
        (_p(r"\b(sitting|sat|stuck|sitt?ing)\b.{0,30}\b(depot|facility|warehouse|hub|customs|same place)\b"), 3, "parcel sitting at a facility"),
        (_p(r"\b(nobody|no one|noone)\b.{0,30}\b(tell|say|know|explain|help)\b"), 1, "nobody can explain"),
        (_p(r"\b(day|days|week|weeks)\b.{0,15}\b(now|late|still|waiting)\b"), 2, "elapsed time complaint"),
        (_p(r"\bestimate\b.{0,25}\b(slid|slip|chang|push|mov)"), 3, "estimate keeps moving"),
        (_p(r"\b(when|eta)\b.{0,25}\b(arriv|turn up|deliver|expect|actually)\b"), 2, "asks for an ETA"),
        (_p(r"\b(expedited|express|next day|two day|2 day|overnight)\b"), 1, "paid for faster shipping"),
        (_p(r"\b(processing|in transit|pending|at the (depot|facility|warehouse))\b"), 1, "stuck in a status"),
        (_p(r"\b(promised|supposed to)\b.{0,20}\b(by|arrive|deliver)\b"), 2, "missed a promised date"),
        (_p(r"\bbefore the\b.{0,20}\b(wedding|birthday|event|weekend|christmas)\b"), 1, "deadline at risk"),
    ],
    IssueCategory.MISSING_DELIVERY: [
        (_p(r"\b(marked|says|shows|records?|status)\b.{0,40}\b(deliver|complete|handed|done|arrived)\b"), 3, "marked delivered"),
        (_p(r"\b(never|not|nothing)\b.{0,25}\b(arrived|received|here|came|showed up|hand)\b"), 3, "nothing received"),
        (_p(r"\b(no|without)\s+(card|knock|note|box|parcel|package|photo)\b"), 2, "no delivery evidence"),
        (_p(r"\b(missing|vanish|disappear|gone|lost|stolen|taken)\b"), 2, "parcel missing"),
        (_p(r"\b(neighbou?r|lobby|mailroom|reception|front desk)\b"), 2, "left with a third party"),
        (_p(r"\b(photo|proof|signature|signed)\b.{0,30}\b(wrong|someone else|not m|isn'?t m)\b"), 3, "proof does not match"),
        (_p(r"\b(signed for by|left with)\b"), 2, "signed for by another person"),
        (_p(r"\b(home|in|here)\s+all\s+day\b"), 2, "customer was present"),
        (_p(r"\bdoorstep\b|\bporch\b"), 1, "doorstep delivery claim"),
    ],
    IssueCategory.DAMAGED_GOODS: [
        (_p(r"\b(broken|smashed|shattered|cracked|crack|snapped|split)\b"), 3, "item broken"),
        (_p(r"\b(damaged?|dented|crushed|bent|scratched|torn|ruined|scrap)\b"), 3, "item damaged"),
        (_p(r"\b(soaked|soaking|wet|damp|water)\b"), 3, "water damage"),
        (_p(r"\b(in|into)\s+(three|two|several|多|pieces)\b|\bin pieces\b"), 3, "arrived in pieces"),
        (_p(r"\b(box|carton|packaging|package)\b.{0,30}\b(crush|destroy|torn|open|damag|flat|wreck)\b"), 2, "packaging damaged"),
        (_p(r"\b(no|without)\s+(padding|protection|packing|bubble)\b"), 2, "packed badly"),
        (_p(r"\brattle"), 2, "rattles"),
        (_p(r"\b(seal|tape)\b.{0,20}\b(already|broken|open)\b"), 2, "seal broken"),
        (_p(r"\b(glass|shard)\b.{0,25}\b(everywhere|cut|floor)\b"), 3, "glass broken"),
        (_p(r"\b(replace|replacement|exchange)\b"), 1, "asks for a replacement"),
    ],
    IssueCategory.ADDRESS_ISSUE: [
        (_p(r"\bwrong\s+(address|house|street|unit|flat|apartment|number|postcode|zip|county|town)\b"), 3, "wrong address"),
        (_p(r"\b(address|postcode|zip|street name)\b.{0,30}\b(wrong|incorrect|missing|spelled|misspel|typo|outdated|old)\b"), 3, "address data wrong"),
        (_p(r"\b(re-?route|redirect|re-?deliver|divert|send it to)\b"), 3, "asks for a reroute"),
        (_p(r"\b(old|previous|former)\s+address\b"), 3, "shipped to a stale address"),
        (_p(r"\b(missing|no)\b.{0,15}\b(unit|flat|apartment|apt|suite)\s*(number|no)?\b"), 3, "incomplete address"),
        (_p(r"\b(instead of|rather than)\b.{0,25}\b(flat|unit|number|\d+)\b"), 2, "delivered to the wrong one"),
        (_p(r"\bno access\b"), 2, "no-access claim"),
        (_p(r"\b(changed|updated)\b.{0,25}\baddress\b"), 2, "address was updated"),
        (_p(r"\b(depot|facility)\b.{0,30}\b(wrong|two towns|another town|miles)\b"), 2, "at the wrong depot"),
        (_p(r"\b(billing address|work address)\b"), 2, "wrong address on file"),
    ],
    IssueCategory.BILLING: [
        (_p(r"\b(charged?|billed|debited|taken)\b.{0,25}\b(twice|two times|double|again)\b"), 3, "charged twice"),
        (_p(r"\bdouble\s+charg"), 3, "double charge"),
        (_p(r"\brefund(ed|s)?\b"), 3, "refund requested"),
        (_p(r"\b(charge|charged|billed)\b.{0,40}\b(not|never|didn'?t|unauthori[sz]ed|without)\b"), 3, "unauthorised charge"),
        (_p(r"\b(did\s*not|didn'?t|never)\s+authori[sz]e|\bunauthori[sz]ed\b"), 3, "charge not authorised"),
        (_p(r"\b(cancel+ed|cancel+ation)\b.{0,60}\b(still|anyway|charged|billed|taken)\b"), 3, "charged after cancelling"),
        (_p(r"\bpromised\b.{0,40}\brefund\b|\brefund\b.{0,40}\b(never came|still (hasn'?t|not)|no sign)\b"), 3, "promised refund not paid"),
        (_p(r"\b(statement|my card|my account)\b.{0,30}\b(charge|charged|debited|taken|fee)\b"), 3, "unexpected charge on statement"),
        (_p(r"\b(money|funds|payment)\b.{0,20}\bleft my (account|card)\b"), 3, "money taken, no order"),
        (_p(r"\b(auto.?renew|renewal|subscription)\b"), 2, "subscription billing"),
        (_p(r"\b(invoice|statement|vat|receipt)\b"), 1, "billing paperwork"),
        (_p(r"\b(fee|surcharge|extra cost)\b"), 2, "unexpected fee"),
        (_p(r"\b(money|funds|payment)\b.{0,30}\b(left|out of pocket|back|gone|missing)\b"), 2, "money not returned"),
        (_p(r"\b(discount|promo|voucher|code)\b.{0,30}\b(not applied|came off|went back|ignored)\b"), 2, "discount not honoured"),
        (_p(r"\b(checkout|total)\b.{0,25}\b(said|showed|was)\b"), 2, "charged more than quoted"),
        (_p(r"\bout of pocket\b"), 2, "out of pocket"),
    ],
    IssueCategory.NOT_A_COMPLAINT: [
        (_p(r"\b(thank you|thanks|thankyou|appreciated?|appreciate it)\b"), 3, "thanks, not a complaint"),
        (_p(r"\b(lovely|great|excellent|well packed|arrived early|keep it up|no notes)\b"), 3, "positive feedback"),
        (_p(r"\b(unsubscribe|seo|marketing|free audit|click here|grow your business)\b"), 3, "spam"),
        (_p(r"\b(automatic reply|out of (the )?office)\b"), 3, "autoreply"),
        (_p(r"\bwrong (company|number)\b|\bis this the (number|line) for\b"), 3, "wrong recipient"),
        (_p(r"\b(do you ship|how much is|can i get a|is it possible)\b"), 2, "pre-sales question"),
        (_p(r"\b(testing|ignore this|test test)\b"), 3, "test message"),
    ],
}

# Severity drivers. These raise the priority of a ticket independently of its
# category, because they describe how bad the experience is, not what it is.
SEVERITY_SIGNALS: list[tuple[re.Pattern[str], float, str]] = [
    (_p(r"\b(unacceptable|disgrace|disgusting|appalling|outrageous|furious|livid)\b"), 0.22, "strong anger"),
    (_p(r"\b(never again|last time|cancel my account|close my account|taking my business)\b"), 0.28, "churn threat"),
    (_p(r"\b(lawyer|solicitor|legal|small claims|trading standards|ombudsman|chargeback)\b"), 0.35, "legal or chargeback threat"),
    (_p(r"\b(trustpilot|review|social media|twitter|facebook|press)\b.{0,25}\b(leave|post|write|tell)\b"), 0.20, "public-review threat"),
    # Safety or injury. Anything matching here makes the case CRITICAL and
    # sends it to a person, so a miss is the expensive error and a
    # false alarm the cheap one -- but not free, because a queue full of
    # "price cut" escalations buries the real ones.
    #
    # The previous pattern was `\b(injur|...|bleed|hurt|...)\b`. The trailing
    # \b demanded a word boundary straight after each stem, so "injur" only
    # ever matched the string "injur": "injured", "injury" and "bleeding" were
    # all missed, along with every burn, cut and fire. Found by testing that
    # an escalation is never downgraded; recorded as docs/BLOCKERS.md §9.
    # The 2,000-row export never phrases an injury any other way than "hurt"
    # or "unsafe", which is why nothing measured it. Each alternative below is
    # pinned in tests, with the innocent phrasings it must not catch.
    (_p(
        r"\b(?:"
        r"injur\w*|bleed\w*|bled|hurt(?:s|ing)?|wound(?:s|ed)?|unsafe|dangerous|hazard\w*"
        # Burns only where a person is burned: "burned my hand", "got burnt",
        # "a burn on her arm". A bare "burn" is not enough -- the typo repair
        # that runs before this turns "burn rate" into "burn late", which
        # slipped past a "not followed by rate" exclusion in testing.
        r"|(?:was|were|got|been|get|gets) (?:badly |severely )?(?:burned|burnt)"
        r"|(?:burned|burnt|burns|burning) (?:my|his|her|their|our|me|him|them|us"
        r"|myself|himself|herself|themselves)"
        r"|burns? (?:on|to) (?:my|his|her|their|our)"
        r"|scald\w*|caught fire|on fire|burst into flames|flames|explod\w*|explosion"
        r"|electric(?:al)? shock|electrocut\w*|fumes|toxic|poison\w*|chok(?:e|ed|es|ing)"
        r"|allergic reaction|anaphyla\w*"
        # Cuts only where a person is cut: "was cut", "cut by", "cut his
        # finger", "cut myself". Not "cut short", "cut off", "cut open",
        # "price cut", or "cut my delivery window".
        r"|(?:was|were|got|been|get|gets) cut(?!\s+(?:short|off|back|down|out|open|up|in half))"
        r"|cut by"
        r"|cut (?:myself|himself|herself|themselves)"
        r"|cut (?:my|his|her|their|our) (?:own )?(?:hands?|fingers?|thumbs?|arms?|legs?"
        r"|foot|feet|face|skin|lips?|palms?|wrists?|head)"
        r"|(?:went|go|gone|taken|rushed|ended up) (?:to|in) (?:the )?(?:hospital|a&e|er|emergency)"
        # The closing boundary the old pattern had and this one briefly did
        # not: without it "hurt" matched the start of "hurtling".
        r")\b"
    ), 0.40, "safety or injury"),
    (_p(r"\b(third|fourth|fifth|3rd|4th)\s+time\b|\bagain and again\b"), 0.20, "repeat contact"),
    (_p(r"\b(wedding|funeral|birthday|hospital|medication|surgery)\b"), 0.18, "time-critical occasion"),
    (_p(r"\b(frustrat|disappoint|upset|angry|annoyed|fed up|sick of)\b"), 0.12, "frustration"),
    (_p(r"\b(anyone there|hello\?|no(body)? (has )?(replied|responded|answered))\b"), 0.15, "no reply received"),
    (_p(r"!{3,}"), 0.08, "emphatic punctuation"),
]

_SHOUT_MIN_LEN = 25


def _shouting(text: str) -> bool:
    """All-caps over a reasonable length, ignoring short acronyms and order refs."""
    letters = [c for c in text if c.isalpha()]
    if len(letters) < _SHOUT_MIN_LEN:
        return False
    return sum(c.isupper() for c in letters) / len(letters) > 0.75


# A signal in the subject counts for a little more than the same signal in the
# body, because the subject is the customer's own one-line summary.
SUBJECT_WEIGHT = 1.25


def score_categories(
    text: str, subject: str = ""
) -> dict[IssueCategory, tuple[float, list[str]]]:
    """Raw weighted score and the matched signal labels, per category."""
    scores: dict[IssueCategory, tuple[float, list[str]]] = {}
    for category, signals in SIGNALS.items():
        total = 0.0
        labels: list[str] = []
        for pattern, weight, label in signals:
            in_body = bool(pattern.search(text))
            in_subject = bool(subject and pattern.search(subject))
            if not (in_body or in_subject):
                continue
            total += weight * (SUBJECT_WEIGHT if in_subject else 1.0)
            labels.append(f"{label} (subject)" if in_subject and not in_body else label)
        scores[category] = (total, labels)
    return scores


def compute_severity(text: str, category: IssueCategory) -> tuple[float, list[str]]:
    """
    Severity in 0..1, with the reasons that produced it.

    Starts from a per-category base, because a missing parcel is inherently worse
    than a tracking page that is a day stale, then adds explicit drivers.
    """
    base = {
        IssueCategory.MISSING_DELIVERY: 0.45,
        IssueCategory.DAMAGED_GOODS: 0.40,
        IssueCategory.BILLING: 0.40,
        IssueCategory.TRACKING_DELAY: 0.25,
        IssueCategory.ADDRESS_ISSUE: 0.25,
        IssueCategory.NOT_A_COMPLAINT: 0.0,
        IssueCategory.UNCLASSIFIED: 0.30,
    }.get(category, 0.30)

    severity = base
    drivers: list[str] = []
    for pattern, bump, label in SEVERITY_SIGNALS:
        if pattern.search(text):
            severity += bump
            drivers.append(label)

    if _shouting(text):
        severity += 0.10
        drivers.append("message in capitals")

    return round(min(1.0, severity), 3), drivers


def classify(
    text: str,
    *,
    min_confidence: float = 0.35,
    subject: str | None = None,
) -> Classification:
    """
    Classify one complaint.

    An empty message is UNCLASSIFIED with zero confidence -- there is nothing to
    read, so a human has to go back to the customer.
    """
    # Match against typo-repaired text. Repair preserves word case, so the
    # all-capitals severity signal still works on the result.
    haystack = repair_typos(f"{subject or ''}\n{text or ''}".strip())
    repaired_subject = repair_typos(subject or "")
    if not haystack:
        return Classification(
            category=IssueCategory.UNCLASSIFIED,
            confidence=0.0,
            severity=0.0,
            severity_drivers=[],
            matched_signals=[],
            method="rules",
        )

    scores = score_categories(haystack, repaired_subject)
    ranked = sorted(scores.items(), key=lambda kv: kv[1][0], reverse=True)
    (top_cat, (top_score, top_labels)) = ranked[0]
    runner_score = ranked[1][1][0] if len(ranked) > 1 else 0.0

    if top_score == 0.0:
        severity, drivers = compute_severity(haystack, IssueCategory.UNCLASSIFIED)
        return Classification(
            category=IssueCategory.UNCLASSIFIED,
            confidence=0.0,
            severity=severity,
            severity_drivers=drivers,
            matched_signals=[],
            method="rules",
        )

    # Confidence combines absolute evidence with the margin over the runner-up.
    # Either being weak pulls confidence down, which is the behaviour we want:
    # plenty of evidence for two categories at once is not confidence.
    evidence = min(1.0, top_score / 7.0)
    margin = (top_score - runner_score) / top_score
    confidence = round(0.45 * evidence + 0.55 * margin, 3)

    # A message that reads as positive feedback or spam is not a complaint even
    # when it mentions an order, so that signal is allowed to win outright.
    not_complaint_score = scores[IssueCategory.NOT_A_COMPLAINT][0]
    if not_complaint_score >= 3 and not_complaint_score >= top_score:
        severity, drivers = compute_severity(haystack, IssueCategory.NOT_A_COMPLAINT)
        return Classification(
            category=IssueCategory.NOT_A_COMPLAINT,
            confidence=round(min(1.0, not_complaint_score / 4.0), 3),
            severity=severity,
            severity_drivers=drivers,
            matched_signals=scores[IssueCategory.NOT_A_COMPLAINT][1],
            method="rules",
        )

    if confidence < min_confidence:
        severity, drivers = compute_severity(haystack, top_cat)
        return Classification(
            category=IssueCategory.UNCLASSIFIED,
            confidence=confidence,
            # The rules' best guess is kept as a hint for the human who picks it up.
            secondary=[top_cat],
            severity=severity,
            severity_drivers=drivers,
            matched_signals=top_labels,
            method="rules",
        )

    # Secondary categories: a real complaint often carries two problems, and the
    # reply has to address both. Anything scoring at least 60% of the winner.
    secondary = [
        cat for cat, (score, _) in ranked[1:]
        if score >= max(3.0, top_score * 0.6) and cat != IssueCategory.NOT_A_COMPLAINT
    ]

    severity, drivers = compute_severity(haystack, top_cat)
    return Classification(
        category=top_cat,
        confidence=confidence,
        secondary=secondary,
        severity=severity,
        severity_drivers=drivers,
        matched_signals=top_labels,
        method="rules",
    )
