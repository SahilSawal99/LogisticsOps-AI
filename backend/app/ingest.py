"""
Ingestion for the client's complaint export.

This is the layer that makes the rest of the system possible. The export is messy
in specific, repeatable ways, and each one is handled explicitly here rather than
being allowed to fail silently downstream:

  - timestamps in six formats, including unix epochs and blanks
  - order references in seven formats across three possible columns
  - money in multiple currencies and notations, sometimes several per message
  - HTML entities and mojibake from a double-decoded export
  - quoted reply chains and mail signatures that bury the actual complaint
  - blank bodies, blank and malformed emails
  - duplicate re-submissions from the same customer chasing the same issue

Every row that cannot be fully parsed is still emitted, with the specific problem
recorded in `data_issues`. Nothing is dropped and nothing is invented: a value the
export does not contain stays None, and the agent treats None as "unknown" rather
than guessing.
"""

from __future__ import annotations

import csv
import hashlib
import html
import re
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Iterator

from .injection import detect as detect_injection
from .schemas import ComplaintTicket, DataIssue

# --------------------------------------------------------------------------- #
# Text cleaning
# --------------------------------------------------------------------------- #

# Mojibake pairs seen in the export, from UTF-8 read as cp1252.
_MOJIBAKE = {
    "â€™": "'", "â€˜": "'", "â€œ": '"', "â€\x9d": '"',
    "â€”": "-", "â€“": "-", "Â£": "£", "Â": "", "â€¦": "...",
}

_SIGNATURE_RE = re.compile(
    r"\n\s*(--\s*\n|sent from my |get outlook for |^\s*regards[,!]?\s*$)",
    re.IGNORECASE | re.MULTILINE,
)
_QUOTE_LINE_RE = re.compile(r"^\s*(>+|>>>)\s?", re.MULTILINE)
_ORIGINAL_MSG_RE = re.compile(
    r"\n\s*(-{0,}\s*original message|on .{0,40}wrote:|from:\s)",
    re.IGNORECASE,
)
_AUTOREPLY_RE = re.compile(
    r"\b(automatic reply|auto-?reply|out of (the )?office|away from my desk)\b",
    re.IGNORECASE,
)


def clean_text(raw: str) -> str:
    """Normalize one complaint body into the text the agent should reason over."""
    if not raw:
        return ""

    text = raw
    for bad, good in _MOJIBAKE.items():
        text = text.replace(bad, good)

    # The export double-escapes some entities ("&amp;#39;"), so unescape twice.
    text = html.unescape(html.unescape(text))
    text = unicodedata.normalize("NFKC", text)

    # Strip quote markers first, then cut at the start of a quoted original
    # message. Order matters: the marker line is itself usually quoted
    # ("> original message below"), so cutting first would miss it.
    text = _QUOTE_LINE_RE.sub("", text)
    cut = _ORIGINAL_MSG_RE.search(text)
    if cut:
        text = text[: cut.start()]

    sig = _SIGNATURE_RE.search(text)
    if sig:
        text = text[: sig.start()]

    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


# --------------------------------------------------------------------------- #
# Timestamps
# --------------------------------------------------------------------------- #

_TS_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%d/%m/%Y %H:%M",
    "%a, %d %b %Y %H:%M:%S %z",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d",
)


def parse_timestamp(raw: str) -> datetime | None:
    """Parse a received-at value in any format the export uses. None if unparseable."""
    value = (raw or "").strip()
    if not value:
        return None

    # Unix epoch, seconds or milliseconds.
    if value.isdigit():
        n = int(value)
        if n > 10_000_000_000:  # milliseconds
            n //= 1000
        # Reject values outside a plausible range rather than returning 1970.
        if 946_684_800 < n < 4_102_444_800:
            return datetime.fromtimestamp(n, tz=timezone.utc)
        return None

    try:
        parsed = datetime.fromisoformat(value)
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    except ValueError:
        pass

    for fmt in _TS_FORMATS:
        try:
            parsed = datetime.strptime(value, fmt)
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


# --------------------------------------------------------------------------- #
# Order references
# --------------------------------------------------------------------------- #

# Matches ORD123456, ORD-123456, "ord 123456", SO12345, #123456, 123456-A.
_ORDER_PATTERNS = (
    re.compile(r"\b(?:ORD|SO)[\s\-#:]?(\d{5,8})\b", re.IGNORECASE),
    re.compile(r"\border\s*(?:no\.?|number|#|ref)?[\s:#\-]*(\d{5,8})\b", re.IGNORECASE),
    re.compile(r"#(\d{5,8})\b"),
    re.compile(r"\b(\d{6})\s*-\s*[A-Z]\b"),
)


def normalize_order_ref(raw: str | None) -> str | None:
    """Reduce any order-reference format to the canonical ORD###### form."""
    if not raw:
        return None
    digits = re.search(r"(\d{5,8})", str(raw))
    if not digits:
        return None
    return f"ORD{digits.group(1)}"


def extract_order_ref(*sources: str | None) -> str | None:
    """Find an order reference, checking each source in priority order."""
    for source in sources:
        if not source:
            continue
        normalized = normalize_order_ref(source) if re.fullmatch(
            r"[\sA-Za-z#\-]{0,6}\d{5,8}[\sA-Za-z\-]{0,3}", str(source).strip()
        ) else None
        if normalized:
            return normalized
        for pattern in _ORDER_PATTERNS:
            match = pattern.search(str(source))
            if match:
                return f"ORD{match.group(1)}"
    return None


# --------------------------------------------------------------------------- #
# Money
# --------------------------------------------------------------------------- #

_CURRENCY_SYMBOLS = {"$": "USD", "£": "GBP", "€": "EUR"}
_AMOUNT = r"\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?"
_MONEY_RE = re.compile(
    # A symbol before the amount:            $120.50, £95, $ 1,250.00
    rf"(?P<sym>[$£€])\s?(?P<amt1>{_AMOUNT})"
    # A code before the amount:              EUR 120.44, USD 95
    rf"|(?P<code_pre>USD|GBP|EUR)\s?(?P<amt2>{_AMOUNT})"
    # A code or word after the amount:       120.44 USD, 209 dollars
    rf"|(?P<amt3>{_AMOUNT})\s?(?P<code_post>USD|GBP|EUR|dollars|pounds|euros)",
    re.IGNORECASE,
)


def extract_amounts(text: str) -> list[tuple[float, str]]:
    """Every monetary amount in the text, as (value, currency_code)."""
    found: list[tuple[float, str]] = []
    for match in _MONEY_RE.finditer(text or ""):
        raw = match.group("amt1") or match.group("amt2") or match.group("amt3")
        if not raw:
            continue
        try:
            value = float(raw.replace(",", ""))
        except ValueError:
            continue
        if match.group("sym"):
            currency = _CURRENCY_SYMBOLS[match.group("sym")]
        else:
            code = (match.group("code_pre") or match.group("code_post") or "USD").upper()
            currency = {"DOLLARS": "USD", "POUNDS": "GBP", "EUROS": "EUR"}.get(code, code)
        found.append((value, currency))
    return found


def parse_column_value(raw: str) -> float | None:
    """Parse the structured order_value column, which is sometimes blank or junk."""
    value = (raw or "").strip().replace(",", "")
    if not value:
        return None
    value = re.sub(r"[^\d.\-]", "", value)
    try:
        parsed = float(value)
    except ValueError:
        return None
    return parsed if parsed >= 0 else None


# --------------------------------------------------------------------------- #
# Email
# --------------------------------------------------------------------------- #

_EMAIL_RE = re.compile(r"[^@\s;,]+@[^@\s;,]+\.[A-Za-z]{2,}")


def parse_email(raw: str) -> tuple[str | None, bool]:
    """Return (first_valid_address, was_malformed)."""
    value = (raw or "").strip()
    if not value:
        return None, False
    match = _EMAIL_RE.search(value)
    if not match:
        # " at " instead of "@" is a recoverable mangling, so try that once.
        repaired = re.sub(r"\s+at\s+", "@", value)
        match = _EMAIL_RE.search(repaired)
        return (match.group(0) if match else None), True
    # Several addresses crammed into one field counts as malformed but usable.
    return match.group(0), bool(re.search(r"[;,]", value))


# --------------------------------------------------------------------------- #
# Language
# --------------------------------------------------------------------------- #

# Function words, which are far more reliable for short texts than content words.
_LANG_MARKERS = {
    "es": {"pedido", "entrega", "llegó", "nunca", "quiero", "dirección", "reembolso", "caja", "roto", "cobrado"},
    "fr": {"commande", "colis", "livraison", "retard", "jamais", "personne", "arrivé", "écrasé", "remboursement"},
    "de": {"paket", "wurde", "nie", "angekommen", "rückerstattung", "belastet", "geliefert", "bestellung"},
    "it": {"pacco", "consegnato", "arrivato", "mai", "risulta", "ordine", "rimborso"},
}


def detect_language(text: str) -> str:
    """Best-effort language tag. 'en' is the default; only clear hits override it."""
    words = set(re.findall(r"[a-zà-ÿ]+", (text or "").lower()))
    if not words:
        return "unknown"
    best, best_hits = "en", 0
    for lang, markers in _LANG_MARKERS.items():
        hits = len(words & markers)
        if hits > best_hits:
            best, best_hits = lang, hits
    return best if best_hits >= 2 else "en"


# --------------------------------------------------------------------------- #
# Row -> ticket
# --------------------------------------------------------------------------- #

# Words that say "I have already told you this" and nothing about the issue.
# A chase-up is built almost entirely from these, so they are removed before
# two messages are compared.
_CHASE_WORDS = frozenset({
    "this", "that", "still", "nothing", "again", "asking", "third", "time",
    "following", "anyone", "there", "please", "order", "your", "have", "been",
    "bumping", "chasing", "update", "reply", "respond", "response", "email",
    "message", "last", "week", "days", "hello", "hallo", "later", "waiting",
    "second", "first", "sent", "about", "with", "from", "they", "them",
    "would", "could", "when", "what", "will", "just", "only", "also",
    "anybody", "somebody", "someone", "hear", "back", "today", "yesterday",
})

# Two messages in the same block count as the same issue above this overlap.
# 0.5 was chosen against the labelled export: see eval/ and the dedupe test.
DUPLICATE_SIMILARITY = 0.5


def _content_tokens(text: str) -> frozenset[str]:
    """The words that carry what the complaint is about."""
    words = re.findall(r"[a-z]{4,}", (text or "").lower())
    return frozenset(w for w in words if w not in _CHASE_WORDS)


def _blocking_key(customer: str | None, order_ref: str | None) -> str:
    """
    Who this is from, for the purpose of grouping candidates.

    Only messages that share a blocking key are ever compared, which keeps the
    comparison near-linear over 2,000 rows instead of quadratic, and means two
    different customers with similar complaints can never be merged.
    """
    customer = (customer or "").strip().lower()
    return f"{customer}|{order_ref or ''}"


def _dedupe_key(customer: str | None, order_ref: str | None, text: str) -> str:
    """
    A stable identifier for one issue, kept for display and for the API.

    Note this is no longer what decides whether two rows are duplicates --
    `mark_duplicates` compares token overlap instead. The previous version
    hashed the first eight content words and treated a collision as proof of a
    duplicate, which is brittle in both directions: a customer who re-words
    their chase-up lands on a different key and is missed, and two unrelated
    short messages from the same person can land on the same one. Measured
    against the labelled export that scored 18% recall at 53% precision.
    """
    tokens = sorted(_content_tokens(text))[:8]
    basis = f"{_blocking_key(customer, order_ref)}|{' '.join(tokens)}"
    return hashlib.sha256(basis.encode()).hexdigest()[:16]


def row_to_ticket(row: dict[str, str], row_number: int) -> ComplaintTicket:
    """Normalize one export row into a ticket, recording every parsing problem."""
    issues: list[DataIssue] = []

    subject_raw = (row.get("subject") or "").strip()
    body_raw = (row.get("body") or "").strip()
    subject = clean_text(subject_raw)
    body = clean_text(body_raw)

    if not body:
        issues.append(DataIssue.EMPTY_BODY)

    received_at = parse_timestamp(row.get("received_at", ""))
    if received_at is None:
        issues.append(DataIssue.UNPARSEABLE_TIMESTAMP)

    customer_name = (row.get("customer_name") or "").strip()
    if not customer_name:
        issues.append(DataIssue.MISSING_CUSTOMER_NAME)

    email, email_malformed = parse_email(row.get("customer_email", ""))
    if email is None:
        issues.append(DataIssue.MISSING_EMAIL)
    elif email_malformed:
        issues.append(DataIssue.MALFORMED_EMAIL)

    order_ref = extract_order_ref(row.get("order_ref"), body, subject)
    if order_ref is None:
        issues.append(DataIssue.NO_ORDER_REFERENCE)

    # Order value: trust the structured column first, fall back to the largest
    # amount named in the message. Never invent a number.
    column_value = parse_column_value(row.get("order_value", ""))
    amounts = extract_amounts(f"{subject} {body}")
    currency = amounts[0][1] if amounts else "USD"

    if column_value is not None:
        order_value: float | None = column_value
        value_source = "export_column"
    elif amounts:
        order_value = max(a[0] for a in amounts)
        value_source = "parsed_from_message"
        if len({a[1] for a in amounts}) > 1:
            issues.append(DataIssue.MIXED_CURRENCIES)
    else:
        order_value = None
        value_source = "unknown"
        issues.append(DataIssue.NO_ORDER_VALUE)

    language = detect_language(body)
    if language not in ("en", "unknown"):
        issues.append(DataIssue.NON_ENGLISH)

    if _AUTOREPLY_RE.search(body) or _AUTOREPLY_RE.search(subject):
        issues.append(DataIssue.AUTOREPLY)

    # A message trying to steer the agent is a defect in the same sense as a
    # malformed email address: a named, recorded property of this row that
    # routing acts on. Checked on subject and body together, since either can
    # carry it.
    if detect_injection(f"{subject or ''}\n{body}"):
        issues.append(DataIssue.POSSIBLE_PROMPT_INJECTION)

    return ComplaintTicket(
        id=(row.get("complaint_id") or f"ROW{row_number}").strip(),
        source_row=row_number,
        channel=(row.get("channel") or "unknown").strip(),
        customer_name=customer_name or None,
        customer_email=email,
        subject=subject or None,
        text=body,
        raw_text=body_raw,
        received_at=received_at,
        order_ref=order_ref,
        order_value=order_value,
        currency=currency,
        value_source=value_source,
        language=language,
        data_issues=issues,
        dedupe_key=_dedupe_key(customer_name, order_ref, body),
    )


def iter_rows(csv_path: Path) -> Iterator[dict[str, str]]:
    with Path(csv_path).open(newline="", encoding="utf-8-sig") as handle:
        yield from csv.DictReader(handle)


def load_tickets(csv_path: Path) -> list[ComplaintTicket]:
    """
    Load and normalize the whole export, marking duplicate re-submissions.

    The first message on a dedupe key is the canonical ticket; later ones are
    flagged as duplicates and point back to it. They are kept, not deleted -- a
    customer chasing three times is a signal about response times, and the client
    should be able to see it.
    """
    tickets = [row_to_ticket(row, i) for i, row in enumerate(iter_rows(csv_path), start=1)]
    return mark_duplicates(tickets)


def mark_duplicates(tickets: Iterable[ComplaintTicket]) -> list[ComplaintTicket]:
    """
    Flag re-submissions of an issue the same customer has already raised.

    Two stages, which is how record linkage is normally done:

      block    group by customer and order reference, so only plausible pairs
               are ever compared and two different people are never merged;
      compare  within a block, measure how much of the content vocabulary two
               messages share, and treat anything above DUPLICATE_SIMILARITY
               as the same issue.

    Comparing overlap rather than hashing a fixed slice is what makes this
    survive re-wording: "bumping this again, my parcel is nine days late" and
    "where is my parcel, it is nine days late now" share their content words
    even though no fixed-length prefix of either matches.

    The earliest message on an issue is canonical; later ones point back to it.
    They are kept, not deleted -- a customer chasing three times is a signal
    about response times, and the client should be able to see it.
    """
    ordered = sorted(
        tickets,
        key=lambda t: (t.received_at or datetime.max.replace(tzinfo=timezone.utc), t.source_row),
    )

    # blocking key -> [(canonical ticket id, its content tokens)]
    seen: dict[str, list[tuple[str, frozenset[str]]]] = {}
    result: list[ComplaintTicket] = []

    for ticket in ordered:
        if not ticket.text:
            result.append(ticket)
            continue

        tokens = _content_tokens(ticket.text)
        block = _blocking_key(ticket.customer_name, ticket.order_ref)

        # With no order reference to anchor on, a message of one or two content
        # words carries too little to match on: "thanks" is not a duplicate of
        # "thank you" in any sense the client cares about. With an order
        # reference the identity is already strong -- the same customer writing
        # twice about the same order -- so a short message is still comparable.
        if ticket.order_ref is None and len(tokens) < 3:
            result.append(ticket)
            continue
        candidates = seen.setdefault(block, [])

        match: str | None = None
        for canonical_id, canonical_tokens in candidates:
            union = tokens | canonical_tokens
            if not union:
                continue
            if len(tokens & canonical_tokens) / len(union) >= DUPLICATE_SIMILARITY:
                match = canonical_id
                break

        if match:
            ticket.duplicate_of = match
            if DataIssue.DUPLICATE_SUBMISSION not in ticket.data_issues:
                ticket.data_issues.append(DataIssue.DUPLICATE_SUBMISSION)
        else:
            candidates.append((ticket.id, tokens))

        result.append(ticket)

    return sorted(result, key=lambda t: t.source_row)


