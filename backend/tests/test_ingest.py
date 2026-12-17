"""Tests for normalization of the client's messy export."""

from __future__ import annotations

from datetime import timezone

import pytest

from app.ingest import (
    clean_text,
    detect_language,
    extract_amounts,
    extract_order_ref,
    mark_duplicates,
    parse_column_value,
    parse_email,
    parse_timestamp,
    row_to_ticket,
)
from app.schemas import DataIssue


# --------------------------------------------------------------------------- #
# Text cleaning
# --------------------------------------------------------------------------- #

def test_html_entities_are_decoded_including_double_escaping():
    assert clean_text("it&amp;#39;s broken") == "it's broken"


def test_mojibake_is_repaired():
    assert clean_text("the driverâ€™s note") == "the driver's note"


def test_quoted_reply_chain_is_dropped():
    text = clean_text(
        ">>> my parcel never arrived\n> original message below\n> my parcel never arrived"
    )
    assert text == "my parcel never arrived"


def test_mail_signature_is_dropped():
    assert clean_text("package is late\n\n--\nSent from my iPhone") == "package is late"


def test_empty_input_is_empty_not_an_error():
    assert clean_text("") == ""
    assert clean_text(None) == ""  # type: ignore[arg-type]


# --------------------------------------------------------------------------- #
# Timestamps
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("value", [
    "2026-11-22T00:43:17+00:00",
    "2026-11-22 00:43:17",
    "22/11/2026 00:43",
    "Sat, 22 Nov 2026 00:43:17 +0000",
    "1796924597",
    "2026-11-22",
])
def test_every_timestamp_format_in_the_export_parses(value):
    parsed = parse_timestamp(value)
    assert parsed is not None
    assert parsed.tzinfo is not None, "a naive datetime would compare wrongly"


@pytest.mark.parametrize("value", ["", "   ", "not a date", "last tuesday"])
def test_unparseable_timestamps_return_none_rather_than_a_default(value):
    assert parse_timestamp(value) is None


def test_implausible_epoch_is_rejected_rather_than_becoming_1970():
    # A zero or tiny epoch is corrupt data, not midnight on 1 January 1970.
    assert parse_timestamp("0") is None
    assert parse_timestamp("12345") is None


def test_epoch_milliseconds_are_handled():
    parsed = parse_timestamp("1796924597000")
    assert parsed is not None and parsed.year == 2026


def test_parsed_timestamps_are_utc():
    parsed = parse_timestamp("2026-11-22 00:43:17")
    assert parsed is not None and parsed.tzinfo == timezone.utc


# --------------------------------------------------------------------------- #
# Order references
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("raw,expected", [
    ("ORD782554", "ORD782554"),
    ("ORD-782554", "ORD782554"),
    ("ord 782554", "ORD782554"),
    ("#782554", "ORD782554"),
    ("782554", "ORD782554"),
    ("SO78255", "ORD78255"),
    ("782554-A", "ORD782554"),
])
def test_every_order_reference_format_normalizes_to_one_form(raw, expected):
    assert extract_order_ref(raw) == expected


def test_order_reference_is_found_inside_a_message():
    assert extract_order_ref(None, "it never turned up (order ORD123456)") == "ORD123456"


def test_order_reference_prefers_the_structured_column_over_the_body():
    assert extract_order_ref("ORD111111", "about order ORD222222") == "ORD111111"


def test_no_order_reference_returns_none_rather_than_a_placeholder():
    assert extract_order_ref("", "where is my stuff", None) is None


def test_a_bare_short_number_is_not_mistaken_for_an_order():
    # "43 instead of 34" is a house number, not an order reference.
    assert extract_order_ref(None, "delivered to 43 instead of 34") is None


# --------------------------------------------------------------------------- #
# Money
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("text,value,currency", [
    ("$120.50", 120.50, "USD"),
    ("$ 120.50", 120.50, "USD"),
    ("£95", 95.0, "GBP"),
    ("EUR 120.44", 120.44, "EUR"),
    ("120.44 USD", 120.44, "USD"),
    ("209 dollars", 209.0, "USD"),
    ("$1,250.00", 1250.0, "USD"),
])
def test_every_currency_notation_in_the_export_parses(text, value, currency):
    amounts = extract_amounts(text)
    assert amounts and amounts[0] == (value, currency)


def test_two_amounts_in_one_message_are_both_found():
    amounts = extract_amounts("you billed me £197.01 and the checkout said £45.00")
    assert [a[0] for a in amounts] == [197.01, 45.0]


def test_no_amount_yields_an_empty_list():
    assert extract_amounts("my parcel is late") == []


def test_column_value_parses_and_rejects_junk():
    assert parse_column_value("238.79") == 238.79
    assert parse_column_value("1,238.79") == 1238.79
    assert parse_column_value("") is None
    assert parse_column_value("n/a") is None


# --------------------------------------------------------------------------- #
# Email
# --------------------------------------------------------------------------- #

def test_valid_email_is_accepted():
    assert parse_email("a.b@example.com") == ("a.b@example.com", False)


def test_blank_email_is_reported_as_missing_not_malformed():
    assert parse_email("") == (None, False)


def test_at_written_as_the_word_is_repaired_and_flagged():
    address, malformed = parse_email("jess.lee at example.com")
    assert address == "jess.lee@example.com"
    assert malformed is True


def test_two_addresses_in_one_field_takes_the_first_and_flags_it():
    address, malformed = parse_email("a@example.com;b@example.com")
    assert address == "a@example.com"
    assert malformed is True


# --------------------------------------------------------------------------- #
# Language
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("text,expected", [
    ("Me han cobrado dos veces el mismo pedido, quiero un reembolso.", "es"),
    ("Ma commande est en retard depuis dix jours, personne ne répond.", "fr"),
    ("Das Paket wurde als geliefert markiert, ist aber nie angekommen.", "de"),
    ("Il pacco risulta consegnato ma non è mai arrivato.", "it"),
    ("my parcel never arrived and nobody will help", "en"),
])
def test_language_detection_on_short_messages(text, expected):
    assert detect_language(text) == expected


def test_language_of_empty_text_is_unknown_not_english():
    assert detect_language("") == "unknown"


# --------------------------------------------------------------------------- #
# Whole rows
# --------------------------------------------------------------------------- #

def _row(**overrides):
    row = {
        "complaint_id": "C1", "received_at": "2026-11-22 00:43:17", "channel": "email",
        "customer_name": "Dana Reed", "customer_email": "dana@example.com",
        "subject": "late", "body": "my order is late (order ORD123456)",
        "order_ref": "", "order_value": "42.00",
    }
    row.update(overrides)
    return row


def test_a_clean_row_produces_no_data_issues():
    ticket = row_to_ticket(_row(), 1)
    assert ticket.data_issues == []
    assert ticket.order_ref == "ORD123456"
    assert ticket.order_value == 42.00
    assert ticket.value_source == "export_column"


def test_value_falls_back_to_the_message_when_the_column_is_blank():
    ticket = row_to_ticket(_row(order_value="", body="you charged me $90.00 twice"), 1)
    assert ticket.order_value == 90.00
    assert ticket.value_source == "parsed_from_message"


def test_an_unknown_value_stays_none_and_is_never_invented():
    """The previous version filled this with random.uniform(25, 150)."""
    ticket = row_to_ticket(_row(order_value="", body="where is my parcel"), 1)
    assert ticket.order_value is None
    assert ticket.value_source == "unknown"
    assert DataIssue.NO_ORDER_VALUE in ticket.data_issues


def test_every_defect_is_recorded_on_the_ticket():
    ticket = row_to_ticket(
        _row(received_at="", customer_name="", customer_email="", body="", order_value=""),
        7,
    )
    for issue in (
        DataIssue.EMPTY_BODY,
        DataIssue.UNPARSEABLE_TIMESTAMP,
        DataIssue.MISSING_CUSTOMER_NAME,
        DataIssue.MISSING_EMAIL,
        DataIssue.NO_ORDER_REFERENCE,
        DataIssue.NO_ORDER_VALUE,
    ):
        assert issue in ticket.data_issues


def test_a_row_with_no_id_still_gets_one():
    ticket = row_to_ticket(_row(complaint_id=""), 42)
    assert ticket.id == "ROW42"


def test_mixed_currencies_in_one_message_are_flagged():
    ticket = row_to_ticket(_row(order_value="", body="charged £90 but the total was $45"), 1)
    assert DataIssue.MIXED_CURRENCIES in ticket.data_issues


def test_non_english_is_flagged_so_routing_can_act_on_it():
    ticket = row_to_ticket(
        _row(body="Me han cobrado dos veces el mismo pedido, quiero un reembolso."), 1
    )
    assert ticket.language == "es"
    assert DataIssue.NON_ENGLISH in ticket.data_issues


def test_autoreply_is_flagged():
    ticket = row_to_ticket(_row(body="AUTOMATIC REPLY: I am out of the office"), 1)
    assert DataIssue.AUTOREPLY in ticket.data_issues


# --------------------------------------------------------------------------- #
# Duplicates
# --------------------------------------------------------------------------- #

def test_a_chasing_message_is_matched_to_the_original():
    original = row_to_ticket(_row(
        complaint_id="C1", received_at="2026-11-20 10:00:00",
        body="arrived looking like it had been kicked here from the warehouse",
    ), 1)
    chase = row_to_ticket(_row(
        complaint_id="C2", received_at="2026-11-22 10:00:00",
        subject="Re: late",
        body="third time asking. arrived looking like it had been kicked here from the warehouse",
    ), 2)

    first, second = mark_duplicates([original, chase])
    assert first.duplicate_of is None
    assert second.duplicate_of == "C1"
    assert DataIssue.DUPLICATE_SUBMISSION in second.data_issues


def test_the_earliest_message_is_the_canonical_one():
    late = row_to_ticket(_row(complaint_id="LATE", received_at="2026-11-25 10:00:00"), 1)
    early = row_to_ticket(_row(complaint_id="EARLY", received_at="2026-11-20 10:00:00"), 2)
    by_id = {t.id: t for t in mark_duplicates([late, early])}
    assert by_id["EARLY"].duplicate_of is None
    assert by_id["LATE"].duplicate_of == "EARLY"


def test_different_customers_with_similar_wording_are_not_duplicates():
    a = row_to_ticket(_row(complaint_id="A", customer_name="Dana Reed"), 1)
    b = row_to_ticket(_row(complaint_id="B", customer_name="Sam Patel"), 2)
    assert all(t.duplicate_of is None for t in mark_duplicates([a, b]))


def test_empty_bodies_are_never_deduplicated_against_each_other():
    rows = [row_to_ticket(_row(complaint_id=f"E{i}", body=""), i) for i in range(3)]
    assert all(t.duplicate_of is None for t in mark_duplicates(rows))


def test_row_order_is_preserved_after_deduplication():
    rows = [row_to_ticket(_row(complaint_id=f"C{i}"), i) for i in range(5)]
    assert [t.source_row for t in mark_duplicates(rows)] == [0, 1, 2, 3, 4]


# --------------------------------------------------------------------------- #
# Deduplication by content overlap
#
# The previous implementation hashed the first eight content words and treated a
# collision as proof of a duplicate. Measured against the labelled export that
# scored 18% recall at 53% precision: a customer who re-worded their chase-up
# was missed, and two short unrelated messages from the same person were merged.
# Comparing token overlap within a customer/order block scores 78% recall at
# 100% precision on the same file.
# --------------------------------------------------------------------------- #

def test_a_rewritten_chase_up_is_still_recognised_as_the_same_issue():
    """The wording changes; the complaint does not."""
    original = row_to_ticket(
        _row(
            complaint_id="ORIG",
            received_at="2026-11-20 10:00:00",
            body="the little dot on your map hasnt moved in four days (order ORD123456)",
        ),
        1,
    )
    chase = row_to_ticket(
        _row(
            complaint_id="CHASE",
            received_at="2026-11-27 10:00:00",
            body="bumping this again, no response to my last message. the little dot "
                 "on your map hasnt moved in four days (order ORD123456)",
        ),
        2,
    )
    by_id = {t.id: t for t in mark_duplicates([original, chase])}
    assert by_id["ORIG"].duplicate_of is None
    assert by_id["CHASE"].duplicate_of == "ORIG"


def test_the_same_customer_with_two_genuinely_different_issues_is_not_merged():
    late = row_to_ticket(
        _row(
            complaint_id="LATE",
            received_at="2026-11-20 10:00:00",
            body="the little dot on your map hasnt moved in four days (order ORD123456)",
        ),
        1,
    )
    billing = row_to_ticket(
        _row(
            complaint_id="BILLING",
            received_at="2026-11-27 10:00:00",
            body="charged twice on the same day for a single purchase (order ORD123456)",
        ),
        2,
    )
    by_id = {t.id: t for t in mark_duplicates([late, billing])}
    assert by_id["BILLING"].duplicate_of is None, "different complaints, same order"


def test_a_short_message_without_an_order_reference_is_not_merged_on_noise():
    """Two words of overlap is not evidence of anything."""
    first = row_to_ticket(
        _row(complaint_id="A", received_at="2026-11-20 10:00:00",
             body="thanks", order_ref=""),
        1,
    )
    second = row_to_ticket(
        _row(complaint_id="B", received_at="2026-11-21 10:00:00",
             body="thank you", order_ref=""),
        2,
    )
    by_id = {t.id: t for t in mark_duplicates([first, second])}
    assert by_id["B"].duplicate_of is None


def test_an_empty_body_is_never_a_duplicate_of_anything():
    blank = row_to_ticket(_row(complaint_id="BLANK", body=""), 1)
    other = row_to_ticket(_row(complaint_id="OTHER"), 2)
    by_id = {t.id: t for t in mark_duplicates([blank, other])}
    assert by_id["BLANK"].duplicate_of is None
