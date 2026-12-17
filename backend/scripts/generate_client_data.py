"""
Generate a realistic *messy* complaint export, standing in for the client's data.

This is deliberately NOT written against the classifier's vocabulary. The phrasing
banks below are idiomatic customer language; the classifier in app/classify.py is
built from general logistics vocabulary and never sees this file. That keeps the
accuracy numbers in eval/ meaningful rather than circular.

The mess modelled here is the mess a real support inbox has:
  - inconsistent order-id and currency formats
  - missing, blank and malformed fields
  - duplicate re-submissions from the same angry customer
  - typos, ALL CAPS, encoding junk, HTML entities
  - non-complaints (thank-yous, spam, wrong company) that must be filtered out
  - multi-issue messages where one label is not enough
  - non-English messages

Usage:
    python -m scripts.generate_client_data --count 2000 --seed 7
"""

from __future__ import annotations

import argparse
import csv
import json
import random
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Ground-truth category keys. These are the generator's intent labels, written to a
# separate file the agent never reads.
LATE = "tracking_delay"
MISSING = "missing_delivery"
DAMAGED = "damaged_goods"
ADDRESS = "address_issue"
BILLING = "billing"
NOT_A_COMPLAINT = "not_a_complaint"

# --------------------------------------------------------------------------- #
# Phrasing banks: idiomatic customer language, intentionally not keyword lists.
# --------------------------------------------------------------------------- #

BODIES = {
    LATE: [
        "its been sitting at the same facility since {date} and nobody can tell me why",
        "promised by {date}. still nothing. this is the third time this has happened",
        "the little dot on your map hasnt moved in four days",
        "I paid extra for two day shipping and we are now on day nine",
        "any idea when this is actually turning up? I keep taking days off work for it",
        "status page says processing. processing for a WEEK?",
        "scan history just stops at the depot. did it fall off a truck",
        "need this before the wedding on {date} or its useless to me",
        "your site said {date}, the carrier says {date}, nobody says the truth",
        "hello? 11 days. eleven. where is it",
        "I ordered this for my mothers birthday and it has not moved an inch",
        "the estimate keeps sliding a day every day, is it ever coming",
    ],
    MISSING: [
        "marked as handed to resident. I am the resident. nothing was handed to me",
        "driver claims he dropped it off but theres nothing here and no card",
        "says complete on your end, nothing on my end. been home all day",
        "photo proof shows someone elses porch. thats not my house",
        "left with a neighbour apparently. which neighbour? I asked all of them",
        "the app says done. my doorstep says otherwise",
        "signed for by someone called J.MARTIN. nobody here is called that",
        "it was taken from the lobby before I got down there",
        "delivered at 2:14pm per your records. I was standing in the doorway at 2:14pm",
        "vanished. no card, no knock, no box. just gone",
        "your records say it arrived tuesday. it did not arrive tuesday",
    ],
    DAMAGED: [
        "opened the box and it is in three pieces",
        "arrived looking like it had been kicked here from the warehouse",
        "the screen is cracked corner to corner, box was fine so this happened before packing",
        "soaked through. everything inside is ruined and smells of damp",
        "there is a tyre mark on the carton. an actual tyre mark",
        "glass everywhere when I cut the tape, cut my hand on it too",
        "dented all down one side and the seal was already broken",
        "it rattles. it did not used to rattle",
        "the lid is snapped off and theres a crack running down the body",
        "whoever packed this used no padding at all, it was loose in an empty box",
        "two of the four arrived intact. the other two are scrap",
    ],
    ADDRESS: [
        "went to flat 4 instead of flat 14, I have told you this twice now",
        "I changed my address with you on {date} and you shipped to the old one anyway",
        "the label is missing my unit number so it sat in the mailroom for a week",
        "its at a depot two towns over, can someone redirect it",
        "driver put no access. there is access. there is a doorbell and a human behind it",
        "you have my billing address on the shipping label",
        "please reroute to my work, nobody is home during the day",
        "postcode on the label is wrong by one letter and now its in the wrong county",
        "delivered to the house number backwards, 43 instead of 34",
        "can you fix the street name, its spelled wrong in your system and keeps bouncing",
    ],
    BILLING: [
        "taken from my card twice for one order. I want one of them back",
        "you billed me {money} and the checkout said {money}",
        "I cancelled this before it shipped and was still charged",
        "returned it on {date}, tracked and received by you, no money back yet",
        "theres a charge on my statement I did not authorise",
        "the renewal went through after I turned auto renew off",
        "charged for shipping that was supposed to be free over {money}",
        "money left my account, no order appeared, no email, nothing",
        "I was promised a refund on the phone three weeks ago and it never came",
        "why is there a {money} fee on this, nobody mentioned a fee",
        "the discount code came off the total then went back on after I paid",
    ],
    NOT_A_COMPLAINT: [
        "just wanted to say the driver was lovely, went out of his way. thank you",
        "arrived early and well packed, no notes, keep it up",
        "GROW YOUR BUSINESS WITH OUR SEO PACKAGE - CLICK HERE FOR A FREE AUDIT",
        "Hi, is this the number for the dentist on the high street?",
        "unsubscribe",
        "do you ship to the channel islands and how much is it",
        "AUTOMATIC REPLY: I am out of the office until Monday",
        "wrong company I think, I was after the furniture place with a similar name",
        "thanks for sorting that so fast, really appreciated",
        "Can I get a VAT invoice for my records please",
        "testing testing ignore this",
    ],
}

# Second issue grafted onto a multi-issue message.
SECOND_ISSUE = {
    LATE: "and now nobody will tell me when the replacement lands",
    MISSING: "and the first one you sent never showed up either",
    DAMAGED: "and the box it did come in was crushed",
    ADDRESS: "and you still have the old address on file",
    BILLING: "and I am still out of pocket for it",
}

SUBJECTS = {
    LATE: ["where is my order", "late delivery", "STILL WAITING", "delivery overdue", "", "order #{oid}", "Re: Re: your order"],
    MISSING: ["package never arrived", "missing parcel", "NOT DELIVERED", "", "order #{oid} missing", "Re: delivery confirmation"],
    DAMAGED: ["damaged on arrival", "broken item", "ARRIVED SMASHED", "", "order #{oid} - damaged", "complaint"],
    ADDRESS: ["wrong address", "delivery address problem", "", "redirect request", "order #{oid}"],
    BILLING: ["billing problem", "double charged", "REFUND", "", "invoice query", "order #{oid} charge"],
    NOT_A_COMPLAINT: ["thank you", "", "enquiry", "Hello", "FW: offer", "question"],
}

FIRST_NAMES = [
    "Sarah", "Michael", "Emily", "David", "Jess", "James", "Amanda", "Rob",
    "Jennifer", "Chris", "Lisa", "Tom", "Priya", "Omar", "Mei", "Ana",
    "Katarzyna", "Dmitri", "Fatima", "Seán", "Björn", "Chloe", "Ade", "Hiro",
]
LAST_NAMES = [
    "Johnson", "Chen", "Rodriguez", "Kim", "Patel", "Wilson", "Lee", "Taylor",
    "Martinez", "Anderson", "Garcia", "Brown", "O'Neill", "Nowak", "Yilmaz",
    "Okafor", "Dubois", "Rossi", "Svensson", "Haddad",
]

# Non-English messages. Real inboxes get these and a keyword classifier will miss
# most of them; that is the point of including them.
FOREIGN = [
    (LATE, "Mi pedido lleva dos semanas sin moverse. Nadie me responde."),
    (LATE, "Ma commande est en retard depuis dix jours, personne ne répond."),
    (MISSING, "Il pacco risulta consegnato ma non è mai arrivato."),
    (MISSING, "Das Paket wurde als geliefert markiert, ist aber nie angekommen."),
    (DAMAGED, "El producto llegó roto, la caja estaba destrozada."),
    (DAMAGED, "Le colis est arrivé complètement écrasé."),
    (BILLING, "Me han cobrado dos veces el mismo pedido, quiero un reembolso."),
    (BILLING, "Ich wurde zweimal belastet und möchte eine Rückerstattung."),
    (ADDRESS, "La dirección de entrega es incorrecta, falta el número de piso."),
]

CHANNELS = ["email", "email", "email", "web_form", "chat", "phone_note", "twitter"]


# --------------------------------------------------------------------------- #
# Additional phrasings.
#
# The first version had ~11 lines per category, so over 2,000 rows the same
# sentence appeared verbatim up to 33 times and the inbox read like a mail
# merge. A real inbox repeats *themes*, not sentences. These extend each bank,
# and _build_body below assembles each message from several slots, so the
# combinations rather than the lines carry the variety.
# --------------------------------------------------------------------------- #

MORE_BODIES = {
    LATE: [
        "tracking hasnt updated since {date} and im starting to think its lost",
        "where is it? ordered {date}, still waiting, no updates, nothing",
        "this was supposed to be next day delivery. it has been a week",
        "ive been home every day this week waiting and nothing has come",
        "the carrier says its with you, you say its with the carrier",
        "can somebody just tell me if this is actually coming or not",
        "ordered {date} and the tracking number you gave me doesnt even work",
        "its showing as in transit for 6 days straight. in transit to where",
        "second week now. do you actually have my order or not",
        "I need to know if this is arriving before {date} or I will cancel",
        "no delivery, no email, no explanation. what is going on",
        "parcel left your warehouse {date} and vanished off the face of the earth",
    ],
    MISSING: [
        "says delivered {date} but theres nothing here, ive checked everywhere",
        "no parcel, no card, no knock. neighbours havent got it either",
        "your driver marked it delivered and I have cameras showing nobody came",
        "the photo proof is of someone elses door, thats not my house",
        "delivered to a safe place apparently. there is no safe place here",
        "ive asked the neighbours, checked the bins, its just not here",
        "marked as handed to resident. I live alone and I was out",
        "it says signed for but I never signed anything",
        "front desk has no record of it and they sign for everything",
        "been marked delivered for three days now and still nothing turned up",
        "your tracking says complete. my doorstep says otherwise",
    ],
    DAMAGED: [
        "arrived with the corner caved in and the contents rattling",
        "box looked like it had been kicked down the street",
        "opened it and half of it is cracked, completely unusable",
        "packaging was soaked and whats inside is ruined",
        "it came in two pieces. literally two pieces",
        "theres a hole in the box and the item inside is scratched to bits",
        "the seal was broken and it looks like its been opened already",
        "screen is cracked right across, must have happened in transit",
        "it was clearly damaged before it got on the van, no padding at all",
        "came crushed flat. I have photos if you want them",
        "the whole thing is bent out of shape, cant use it like this",
    ],
    ADDRESS: [
        "youve got my old address, I moved {date} and updated it on the site",
        "the flat number is missing so the driver cant find me",
        "its going to the wrong postcode, keeps bouncing back",
        "I put the delivery address in and it used the billing one instead",
        "can you redirect it, I gave the wrong house number by mistake",
        "the address on the label is a mix of my old street and new town",
        "it keeps getting delivered to number 4 instead of 14",
        "your system dropped the second line of my address again",
        "I need this sent to my work address not home, can you change it",
    ],
    BILLING: [
        "charged {money} twice on the same day for one order",
        "you took {money} and the order was cancelled, where is my money",
        "the checkout said {money} but my statement says {money}",
        "ive been charged for a subscription I cancelled months ago",
        "refund was promised {date} and nothing has come through",
        "theres a {money} fee on here that nobody can explain to me",
        "paid {money} for shipping on an order that never arrived",
        "my card has been charged but the order says payment pending",
        "you have taken the money out twice and only sent one parcel",
        "I was quoted {money} and billed {money}, thats not what I agreed to",
    ],
    NOT_A_COMPLAINT: [
        "just wanted to say the driver was lovely, very helpful",
        "do you deliver to the channel islands?",
        "whats your returns policy for unopened items",
        "AUTOMATIC REPLY: I am out of the office until {date}",
        "please remove me from your mailing list",
        "can I change my delivery slot to the afternoon",
        "quick question, do you do gift wrapping",
        "thanks, arrived earlier than expected, great service",
        "is there a discount code for first orders",
    ],
}

for _cat, _extra in MORE_BODIES.items():
    BODIES[_cat].extend(_extra)


# Slot banks. A message is assembled from some of these, so the variety comes
# from combinations rather than from the length of any one list.

OPENERS = [
    "", "", "", "", "",                     # most messages start straight in
    "hi", "hi there", "hello", "morning", "good morning", "hey",
    "to whom it may concern", "dear sir/madam", "hi team", "hello again",
]

DETAILS = [
    "", "", "", "",
    "ordered on {date}",
    "this was ordered {date}",
    "order went in on {date}",
    "ive already rung twice about this",
    "ive emailed about this before",
    "this is the second time ive had to contact you",
    "your chat agent told me to email instead",
    "I have the confirmation email in front of me",
    "the tracking link you sent doesnt load",
    "I paid extra for the faster delivery",
    "its a gift and Im running out of time",
    "I need it for work on monday",
    "ive got the receipt if you need it",
]

ESCALATIONS = [
    "", "", "", "", "", "",                 # most people are not shouting
    "this is unacceptable",
    "Im honestly losing patience now",
    "I have never had service this bad",
    "if this isnt sorted Im going to my bank",
    "Ill be taking this further if I dont hear back",
    "Im done with this, cancel the whole thing",
    "I will be leaving a review about this",
    "this is the last time I order from you",
    "I want to speak to a manager",
]

ASKS = [
    "", "", "",
    "can someone please get back to me",
    "please can you look into this",
    "what are you going to do about it",
    "I want a refund",
    "I want a replacement sent out",
    "please just tell me where it is",
    "can you call me back today",
    "I need an answer today please",
    "let me know what happens next",
    "please confirm youve received this",
]

SIGNOFFS = [
    "", "", "", "", "", "", "",
    "thanks", "thanks in advance", "cheers", "regards", "many thanks",
    "kind regards", "thank you", "ta",
]

def _money(rng: random.Random) -> str:
    """A monetary amount in one of the many formats a real inbox contains."""
    v = round(rng.uniform(8.0, 480.0), 2)
    style = rng.randrange(8)
    if style == 0:
        return f"${v:.2f}"
    if style == 1:
        return f"${int(v)}"
    if style == 2:
        return f"{v:.2f} USD"
    if style == 3:
        return f"£{v:.2f}"
    if style == 4:
        return f"EUR {v:.2f}"
    if style == 5:
        return f"{int(v)} dollars"
    if style == 6:
        return f"$ {v:.2f}"
    return f"{v:.2f}"


def _order_id(rng: random.Random) -> str:
    """An order reference in one of the formats the client's systems emit."""
    n = rng.randrange(100000, 999999)
    style = rng.randrange(7)
    if style == 0:
        return f"ORD{n}"
    if style == 1:
        return f"ORD-{n}"
    if style == 2:
        return f"ord {n}"
    if style == 3:
        return f"#{n}"
    if style == 4:
        return str(n)
    if style == 5:
        return f"SO{n % 100000}"
    return f"{n}-A"


def _date(rng: random.Random) -> str:
    """A date in one of several inconsistent formats."""
    d = datetime.now(timezone.utc) - timedelta(days=rng.randrange(1, 40))
    return rng.choice([
        d.strftime("%d/%m/%Y"), d.strftime("%m-%d-%y"), d.strftime("%B %d"),
        d.strftime("%d %b"), d.strftime("%Y-%m-%d"), "last tuesday", "the 3rd",
    ])


def _typo(text: str, rng: random.Random) -> str:
    """Swap two adjacent characters a few times, the way fast typing does."""
    chars = list(text)
    for _ in range(rng.randrange(1, 4)):
        if len(chars) < 6:
            break
        i = rng.randrange(len(chars) - 1)
        chars[i], chars[i + 1] = chars[i + 1], chars[i]
    return "".join(chars)


def _mess_up(text: str, rng: random.Random) -> str:
    """Apply the surface noise of a real inbox."""
    roll = rng.random()
    if roll < 0.12:
        text = text.upper()
    elif roll < 0.18:
        text = text.lower()

    if rng.random() < 0.22:
        text = _typo(text, rng)
    if rng.random() < 0.10:
        # HTML entities surviving a bad form export
        text = text.replace("'", "&#39;").replace("&", "&amp;")
    if rng.random() < 0.08:
        text = f"  {text}\n\n\n--\nSent from my iPhone  "
    if rng.random() < 0.06:
        # mojibake from a double-decoded export
        text = text.replace("'", "â€™")
    if rng.random() < 0.09:
        text += "!" * rng.randrange(2, 7)
    if rng.random() < 0.05:
        text = f">>> {text}\n> original message below\n> " + text[:40]
    return text


def _email(name: str, rng: random.Random) -> str:
    """An email address, sometimes blank, sometimes malformed."""
    roll = rng.random()
    if roll < 0.04:
        return ""
    slug = unicodedata.normalize("NFKD", name.lower().replace(" ", "."))
    slug = slug.encode("ascii", "ignore").decode()
    addr = f"{slug}{rng.randrange(1, 99)}@{rng.choice(['example.com', 'mail.co.uk', 'webmail.de'])}"
    if roll < 0.07:
        return addr.replace("@", " at ")  # malformed
    if roll < 0.09:
        return f"{addr};{slug}.alt@example.com"  # two addresses in one field
    return addr


def _format_timestamp(d: datetime, rng: random.Random) -> str:
    """Render one moment in one of the formats the export actually contains."""
    style = rng.randrange(6)
    if style == 0:
        return d.isoformat()
    if style == 1:
        return d.strftime("%Y-%m-%d %H:%M:%S")
    if style == 2:
        return d.strftime("%d/%m/%Y %H:%M")
    if style == 3:
        return str(int(d.timestamp()))
    if style == 4:
        return ""
    return d.strftime("%a, %d %b %Y %H:%M:%S +0000")


def _timestamp(rng: random.Random, after: datetime | None = None) -> str:
    """
    A received-at timestamp in one of several formats, occasionally blank.

    `after` pins a chase-up to a moment later than the message it chases. A
    chase-up that arrives before its own original is not a thing that happens,
    and generating one made the earliest message on an issue the chase-up
    rather than the complaint -- so deduplication picked the wrong row as
    canonical and every pair was counted backwards.
    """
    if after is not None:
        d = after + timedelta(hours=rng.randrange(6, 24 * 10))
    else:
        d = datetime.now(timezone.utc) - timedelta(hours=rng.randrange(1, 24 * 60))
    style = rng.randrange(6)
    if style == 0:
        return d.isoformat()
    if style == 1:
        return d.strftime("%Y-%m-%d %H:%M:%S")
    if style == 2:
        return d.strftime("%d/%m/%Y %H:%M")
    if style == 3:
        return str(int(d.timestamp()))
    if style == 4:
        return ""
    return d.strftime("%a, %d %b %Y %H:%M:%S +0000")


def _fill(text: str, rng: random.Random) -> str:
    """Substitute each placeholder independently, so two amounts really differ."""
    while "{date}" in text:
        text = text.replace("{date}", _date(rng), 1)
    while "{money}" in text:
        text = text.replace("{money}", _money(rng), 1)
    return text


def _join(parts: list[str], rng: random.Random) -> str:
    """
    Join the slots the way people actually punctuate.

    Real complaints are not well-formed paragraphs: some run on with commas,
    some are full stops, plenty have no terminator at all.
    """
    parts = [p.strip() for p in parts if p and p.strip()]
    if not parts:
        return ""
    out = parts[0]
    for part in parts[1:]:
        sep = rng.choices([". ", ", ", " - ", "\n", " ", "... "],
                          weights=[40, 22, 8, 14, 10, 6], k=1)[0]
        out += sep + part
    return out


def _build_body(
    category: str, rng: random.Random, channel: str = "email"
) -> tuple[str, list[str]]:
    """
    Assemble one message from slots, in the register of its channel.

    Return (body_text, ground_truth_labels).

    Channel matters more than it looks. The same complaint arrives as three
    lowercase words on Twitter, as a paragraph with a greeting by email, and as
    a third-person note when an agent types up a phone call -- and an agent that
    only ever saw the email register would do badly on the other two.
    """
    labels = [category]
    core = _fill(rng.choice(BODIES[category]), rng)

    # Multi-issue messages: a real complaint often carries two problems.
    if category != NOT_A_COMPLAINT and rng.random() < 0.13:
        second = rng.choice([c for c in SECOND_ISSUE if c != category])
        core = f"{core} {SECOND_ISSUE[second]}"
        labels.append(second)

    if channel == "twitter":
        # Short, lowercase, no greeting, occasionally an @handle.
        body = core if rng.random() < 0.75 else _join([core, _fill(rng.choice(ASKS), rng)], rng)
        if rng.random() < 0.30:
            body = f"@logisticsco {body}"
        return body.lower() if rng.random() < 0.6 else body, labels

    if channel == "phone_note":
        # An agent typing up a call: third person, clipped, often with a note.
        opener = rng.choice([
            "Customer called re:", "Caller reports", "Inbound call -",
            "Cust phoned about", "Call log:",
        ])
        tail = rng.choice(["", "", "Advised we would investigate.",
                           "Promised callback.", "Customer very upset.",
                           "Asked to be called back today."])
        return _join([f"{opener} {core}", tail], rng), labels

    if channel == "chat":
        # Live chat arrives in fragments, sometimes several lines at once.
        parts = [core]
        if rng.random() < 0.45:
            parts.append(_fill(rng.choice(DETAILS), rng))
        if rng.random() < 0.35:
            parts.append(_fill(rng.choice(ASKS), rng))
        return "\n".join(p for p in parts if p.strip()), labels

    if channel == "web_form":
        # A form field: terse, no greeting, no sign-off.
        parts = [core]
        if rng.random() < 0.40:
            parts.append(_fill(rng.choice(DETAILS), rng))
        if rng.random() < 0.30:
            parts.append(_fill(rng.choice(ESCALATIONS), rng))
        return _join(parts, rng), labels

    # email: the fullest register, and the only one that greets and signs off.
    parts = [
        rng.choice(OPENERS),
        core,
        _fill(rng.choice(DETAILS), rng),
        rng.choice(ESCALATIONS) if rng.random() < 0.35 else "",
        _fill(rng.choice(ASKS), rng),
        rng.choice(SIGNOFFS),
    ]
    return _join(parts, rng), labels


def generate(count: int, seed: int) -> tuple[list[dict], list[dict]]:
    rng = random.Random(seed)
    rows: list[dict] = []
    labels: list[dict] = []

    weights = {LATE: 0.30, MISSING: 0.20, DAMAGED: 0.18, ADDRESS: 0.12,
               BILLING: 0.15, NOT_A_COMPLAINT: 0.05}
    cats = list(weights)
    wts = [weights[c] for c in cats]

    i = 0
    while len(rows) < count:
        i += 1
        category = rng.choices(cats, weights=wts, k=1)[0]
        name = f"{rng.choice(FIRST_NAMES)} {rng.choice(LAST_NAMES)}"
        oid = _order_id(rng)
        # The channel is chosen first because it decides the register the
        # message is written in, not just a column in the export.
        channel = rng.choice(CHANNELS)

        # A few per cent of messages arrive in another language.
        if rng.random() < 0.04:
            category, body = rng.choice(FOREIGN)
            gt_labels = [category]
        else:
            body, gt_labels = _build_body(category, rng, channel)

        # Order reference: present in the body only sometimes, and in a
        # dedicated column even less often. This is the hard part for the agent.
        has_oid_in_body = rng.random() < 0.55
        if has_oid_in_body and category != NOT_A_COMPLAINT:
            body = f"{body} (order {oid})" if rng.random() < 0.5 else f"{oid} - {body}"

        subject = rng.choice(SUBJECTS[category]).replace("{oid}", oid)
        body = _mess_up(body, rng)

        # ~3% of rows have an empty body - the real export has these too.
        if rng.random() < 0.03:
            body = ""

        sent_at = datetime.now(timezone.utc) - timedelta(hours=rng.randrange(1, 24 * 60))
        row = {
            "complaint_id": f"C{100000 + i}",
            "received_at": _format_timestamp(sent_at, rng),
            "channel": channel,
            "customer_name": name if rng.random() > 0.06 else "",
            "customer_email": _email(name, rng),
            "subject": subject,
            "body": body,
            # Structured columns the client's system half-populates.
            "order_ref": oid if rng.random() < 0.35 else "",
            "order_value": (f"{rng.uniform(8, 480):.2f}" if rng.random() < 0.40 else ""),
        }
        rows.append(row)
        labels.append({
            "complaint_id": row["complaint_id"],
            "labels": gt_labels,
            "primary": gt_labels[0],
        })

        # Duplicate re-submissions: the same customer chasing the same issue.
        if rng.random() < 0.06 and len(rows) < count:
            i += 1
            dup = dict(row)
            dup["complaint_id"] = f"C{100000 + i}"
            dup["received_at"] = _format_timestamp(
                sent_at + timedelta(hours=rng.randrange(6, 24 * 10)), rng
            )
            dup["subject"] = f"Re: {row['subject']}" if row["subject"] else "following up"
            # A chase-up quotes a bit of the original and adds a new opener.
            # Three fixed stems made every duplicate in the export look alike;
            # the dedupe logic was being tested against its own fixture.
            chase = rng.choice([
                "following up on this, still nothing",
                "ANYONE THERE?", "third time asking", "still waiting",
                "any update on this?", "bumping this again",
                "a week later and still no reply", "hello? anyone?",
                "chasing this up again", "no response to my last message",
                "this is my third email", "please can someone respond",
            ])
            # Quoted from the START of the original, the way a reply quotes a
            # thread. A random slice out of the middle shares no opening words
            # with the original, so nothing downstream can tell the two are the
            # same issue -- which is a property of the fixture, not of reality.
            snippet = row["body"][:90].rsplit(" ", 1)[0].rstrip()
            dup["body"] = _join([chase, snippet], rng) if snippet else chase
            dup["channel"] = rng.choice(CHANNELS)
            rows.append(dup)
            labels.append({
                "complaint_id": dup["complaint_id"],
                "labels": gt_labels,
                "primary": gt_labels[0],
                "duplicate_of": row["complaint_id"],
            })

    return rows[:count], labels[:count]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--count", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--holdout", type=int, default=200,
                    help="rows reserved as the labelled evaluation set")
    args = ap.parse_args()

    rows, labels = generate(args.count, args.seed)

    data_dir = Path(__file__).resolve().parent.parent / "data"
    eval_dir = Path(__file__).resolve().parent.parent / "eval"
    data_dir.mkdir(exist_ok=True)
    eval_dir.mkdir(exist_ok=True)

    # The export the agent is pointed at. No labels in it.
    raw = data_dir / "complaints_raw.csv"
    with raw.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)

    # Ground truth, kept out of the serving path entirely.
    rng = random.Random(args.seed + 1)
    holdout_ids = set(r["complaint_id"] for r in rng.sample(rows, args.holdout))
    with (eval_dir / "holdout_labels.json").open("w", encoding="utf-8") as f:
        json.dump([l for l in labels if l["complaint_id"] in holdout_ids], f, indent=2)
    with (eval_dir / "all_labels.json").open("w", encoding="utf-8") as f:
        json.dump(labels, f, indent=2)

    print(f"wrote {len(rows)} rows -> {raw}")
    print(f"wrote {args.holdout} labelled rows -> {eval_dir / 'holdout_labels.json'}")


if __name__ == "__main__":
    main()
