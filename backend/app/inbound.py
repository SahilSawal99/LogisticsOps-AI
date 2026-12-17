"""
Real-time inbound complaints, from whatever the client already uses.

Until now the only way in was a CSV loaded at startup. This is the live path:
a provider receives an email or a WhatsApp message, POSTs it here, and the
complaint is normalised, stored and triaged while the customer is still
looking at their phone.

**One endpoint, one adapter per provider.** `POST /api/inbound/{provider}`
does the same five things every time — verify, parse, de-duplicate, store,
triage — and the adapter's only job is to turn one provider's request into an
`InboundMessage`. Adding a channel is a new adapter and nothing else.

The part that carries the risk is verification, because this is the one
endpoint in the service that is deliberately reachable without an operator
key. A webhook URL is public by nature, so anything that reaches it is
untrusted until proven otherwise:

  Twilio    HMAC-SHA1 over the full URL plus the sorted POST parameters,
            base64, compared in constant time. This is Twilio's documented
            scheme and it covers the body, so a tampered field fails.
  Mailgun   HMAC-SHA256 over `timestamp + token`, hex. The timestamp is
            checked against a window and the token is remembered, so a
            captured request cannot be replayed.
  SendGrid  **Inbound Parse is not signed by any shared secret.** That is a
            property of the product, not an omission here, and pretending
            otherwise would be the dangerous choice. A bearer token on the
            webhook URL is required instead, and the limits of that are
            written down rather than glossed over.

Everything else about this module exists because providers retry. A webhook
that times out, or answers 500, is sent again — often several times — so the
same complaint arrives twice and must not become two tickets. Every message
carries a provider-side id, and that id is unique in the database.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Protocol
from urllib.parse import urlencode

from .config import Settings

logger = logging.getLogger(__name__)


class InboundRejected(Exception):
    """
    The request is not acceptable, with the status to answer.

    A rejected webhook must say *which* kind of wrong it is. 401 tells a
    provider its signature is wrong, which someone can fix; 400 tells it the
    payload is malformed, which is a different fix. Answering 500 to either
    makes the provider retry something that will never work.
    """

    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


@dataclass
class InboundMessage:
    """
    One complaint, normalised out of whatever shape it arrived in.

    `external_id` is the provider's own identifier for the message and is what
    makes delivery idempotent. Every adapter must supply one; where a provider
    does not give one, the adapter derives it from the content so the same
    message always produces the same id.
    """

    provider: str
    external_id: str
    channel: str
    text: str
    subject: str | None = None
    customer_name: str | None = None
    customer_email: str | None = None
    customer_phone: str | None = None
    received_at: datetime | None = None
    raw: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.external_id:
            raise InboundRejected(400, "the message carries no identifier")
        if not (self.text or "").strip() and not (self.subject or "").strip():
            raise InboundRejected(400, "the message has no subject and no body")


class InboundAdapter(Protocol):
    """What a provider integration has to supply."""

    name: str
    channel: str

    def verify(
        self, *, url: str, headers: dict[str, str], form: dict[str, str],
        body: bytes, settings: Settings,
    ) -> None:
        """Raise InboundRejected unless this request really came from the provider."""

    def parse(self, *, form: dict[str, str], body: bytes) -> InboundMessage:
        """Turn the request into an InboundMessage, or raise InboundRejected."""


# --------------------------------------------------------------------------- #
# Shared helpers
# --------------------------------------------------------------------------- #

_EMAIL_IN_FROM = re.compile(r"<([^>]+)>")
_NAME_IN_FROM = re.compile(r'^\s*"?([^"<]+?)"?\s*<')


def split_from(value: str) -> tuple[str | None, str | None]:
    """
    `"Mei Chen" <mei@example.com>` -> ("Mei Chen", "mei@example.com").

    A bare address with no display name is common and gives (None, address);
    inventing a name from the local part would put a guess in front of a
    customer.
    """
    value = (value or "").strip()
    if not value:
        return None, None
    email_match = _EMAIL_IN_FROM.search(value)
    email = (email_match.group(1) if email_match else value).strip().lower() or None
    name_match = _NAME_IN_FROM.match(value)
    name = name_match.group(1).strip() if name_match else None
    return (name or None), email


def _require_secret(secret: str, provider: str) -> str:
    if not secret:
        raise InboundRejected(
            503,
            f"{provider} inbound is not configured on this deployment; "
            "its signing secret is unset, so no request can be verified.",
        )
    return secret


def _constant_time(expected: str, presented: str) -> bool:
    return hmac.compare_digest(expected, presented)


# A small, bounded memory of recently seen single-use tokens. Mailgun's token
# may only be accepted once inside the timestamp window, which is what stops a
# captured request being replayed within it.
class _SeenTokens:
    def __init__(self, max_entries: int = 4096) -> None:
        self._max = max_entries
        self._seen: dict[str, float] = {}

    def add_if_new(self, token: str, ttl_seconds: float) -> bool:
        now = time.monotonic()
        # Drop anything past the window before deciding; without this the dict
        # only ever grows and old tokens stay rejected forever.
        self._seen = {t: at for t, at in self._seen.items() if now - at < ttl_seconds}
        if token in self._seen:
            return False
        if len(self._seen) >= self._max:
            self._seen.pop(next(iter(self._seen)), None)
        self._seen[token] = now
        return True


_mailgun_tokens = _SeenTokens()


# --------------------------------------------------------------------------- #
# Twilio: WhatsApp and SMS
# --------------------------------------------------------------------------- #


class TwilioAdapter:
    """
    Twilio's inbound webhook for WhatsApp and SMS.

    Signature scheme, as Twilio documents it: take the full request URL, append
    each POST parameter as name immediately followed by value in lexicographic
    order by name, HMAC-SHA1 the result with the account's auth token, and
    base64 the digest. Because the parameters are in the signed string, a
    changed message body fails verification.
    """

    name = "twilio"
    channel = "whatsapp"

    def verify(
        self, *, url: str, headers: dict[str, str], form: dict[str, str],
        body: bytes, settings: Settings,
    ) -> None:
        token = _require_secret(settings.twilio_auth_token, "Twilio")
        presented = headers.get("x-twilio-signature", "")
        if not presented:
            raise InboundRejected(401, "missing X-Twilio-Signature")

        signed = url + "".join(f"{k}{form[k]}" for k in sorted(form))
        expected = base64.b64encode(
            hmac.new(token.encode(), signed.encode(), hashlib.sha1).digest()
        ).decode()

        if not _constant_time(expected, presented):
            raise InboundRejected(401, "Twilio signature does not match")

    def parse(self, *, form: dict[str, str], body: bytes) -> InboundMessage:
        sender = form.get("From", "")
        # "whatsapp:+447700900123" or a bare "+447700900123" for SMS.
        channel = "whatsapp" if sender.startswith("whatsapp:") else "sms"
        phone = sender.split(":", 1)[-1].strip() or None

        return InboundMessage(
            provider=self.name,
            external_id=form.get("MessageSid") or form.get("SmsMessageSid") or "",
            channel=channel,
            text=(form.get("Body") or "").strip(),
            subject=None,          # neither WhatsApp nor SMS has one
            customer_name=(form.get("ProfileName") or "").strip() or None,
            customer_phone=phone,
            received_at=datetime.now(timezone.utc),
            raw={k: v for k, v in form.items() if k != "Body"},
        )


# --------------------------------------------------------------------------- #
# Mailgun: inbound email
# --------------------------------------------------------------------------- #


class MailgunAdapter:
    """
    Mailgun's inbound route POST.

    Signature scheme: HMAC-SHA256 of `timestamp + token`, keyed by the signing
    key, hex-encoded. The digest does not cover the body, so the timestamp
    window and the single-use token are what make a captured request useless
    rather than merely stale.
    """

    name = "mailgun"
    channel = "email"

    def verify(
        self, *, url: str, headers: dict[str, str], form: dict[str, str],
        body: bytes, settings: Settings,
    ) -> None:
        key = _require_secret(settings.mailgun_signing_key, "Mailgun")
        timestamp = form.get("timestamp", "")
        token = form.get("token", "")
        signature = form.get("signature", "")
        if not (timestamp and token and signature):
            raise InboundRejected(401, "missing Mailgun timestamp, token or signature")

        try:
            age = abs(time.time() - float(timestamp))
        except ValueError:
            raise InboundRejected(401, "Mailgun timestamp is not a number") from None
        if age > settings.inbound_timestamp_tolerance_seconds:
            raise InboundRejected(
                401, f"Mailgun timestamp is {age:.0f}s old, outside the accepted window"
            )

        expected = hmac.new(
            key.encode(), f"{timestamp}{token}".encode(), hashlib.sha256
        ).hexdigest()
        if not _constant_time(expected, signature):
            raise InboundRejected(401, "Mailgun signature does not match")

        # The signature alone would let the same request be replayed until the
        # window closed. The token is single-use, so it cannot.
        if not _mailgun_tokens.add_if_new(
            token, settings.inbound_timestamp_tolerance_seconds
        ):
            raise InboundRejected(401, "this Mailgun token has already been used")

    def parse(self, *, form: dict[str, str], body: bytes) -> InboundMessage:
        name, email = split_from(form.get("from") or form.get("sender") or "")
        text = (form.get("stripped-text") or form.get("body-plain") or "").strip()
        return InboundMessage(
            provider=self.name,
            external_id=(form.get("Message-Id") or form.get("message-id") or "").strip(),
            channel=self.channel,
            text=text,
            subject=(form.get("subject") or "").strip() or None,
            customer_name=name,
            customer_email=email,
            received_at=datetime.now(timezone.utc),
            raw={"recipient": form.get("recipient"), "sender": form.get("sender")},
        )


# --------------------------------------------------------------------------- #
# SendGrid: inbound email
# --------------------------------------------------------------------------- #


class SendGridAdapter:
    """
    SendGrid Inbound Parse.

    **Inbound Parse carries no shared-secret signature.** SendGrid signs its
    *Event* webhook with ECDSA; Inbound Parse is not the same product and does
    not. So this verifies a bearer token that you put on the webhook URL
    itself, and the limits of that are worth stating plainly rather than
    hiding behind the word "verified":

      - the token travels in a header over TLS, so it is not on the wire in
        clear, but anyone who learns the URL and token can post to it;
      - it does not authenticate the *content*, only the caller, so unlike
        Twilio there is no protection against a tampered body;
      - rotate it by changing one environment variable and the SendGrid route.

    Where that is not good enough, put the endpoint behind an allow-list of
    SendGrid's published egress ranges, or use Mailgun, which signs.
    """

    name = "sendgrid"
    channel = "email"

    def verify(
        self, *, url: str, headers: dict[str, str], form: dict[str, str],
        body: bytes, settings: Settings,
    ) -> None:
        secret = _require_secret(settings.sendgrid_inbound_token, "SendGrid")
        presented = headers.get("authorization", "")
        scheme, _, value = presented.partition(" ")
        if scheme.lower() != "bearer" or not value:
            raise InboundRejected(401, "missing bearer token")
        if not _constant_time(secret, value.strip()):
            raise InboundRejected(401, "bearer token does not match")

    def parse(self, *, form: dict[str, str], body: bytes) -> InboundMessage:
        name, email = split_from(form.get("from") or "")
        text = (form.get("text") or "").strip()
        subject = (form.get("subject") or "").strip() or None

        # Inbound Parse does not always pass the original Message-Id. Falling
        # back to a content hash keeps delivery idempotent: a retry of the same
        # message produces the same id, so it cannot become a second ticket.
        external_id = (form.get("message_id") or "").strip()
        if not external_id:
            digest = hashlib.sha256(
                f"{email}|{subject}|{text}".encode()
            ).hexdigest()[:32]
            external_id = f"sendgrid-content-{digest}"

        return InboundMessage(
            provider=self.name,
            external_id=external_id,
            channel=self.channel,
            text=text,
            subject=subject,
            customer_name=name,
            customer_email=email,
            received_at=datetime.now(timezone.utc),
            raw={"to": form.get("to"), "envelope": form.get("envelope")},
        )


ADAPTERS: dict[str, InboundAdapter] = {
    adapter.name: adapter
    for adapter in (TwilioAdapter(), MailgunAdapter(), SendGridAdapter())
}


def get_adapter(provider: str) -> InboundAdapter:
    adapter = ADAPTERS.get((provider or "").strip().lower())
    if adapter is None:
        raise InboundRejected(
            404,
            f"no inbound adapter named {provider!r}; "
            f"configured: {', '.join(sorted(ADAPTERS))}",
        )
    return adapter


def signed_twilio_request(url: str, form: dict[str, str], auth_token: str) -> str:
    """
    Produce the signature Twilio would send.

    Exported because the tests use it to build genuine requests rather than
    asserting against a hardcoded string: a test that checks the verifier
    against its own output proves nothing, so the test signs the way Twilio
    documents and the verifier has to agree.
    """
    signed = url + "".join(f"{k}{form[k]}" for k in sorted(form))
    return base64.b64encode(
        hmac.new(auth_token.encode(), signed.encode(), hashlib.sha1).digest()
    ).decode()


def signed_mailgun_fields(signing_key: str, timestamp: str | None = None,
                          token: str = "t-abc123") -> dict[str, str]:
    """The timestamp/token/signature trio Mailgun would send. Used by the tests."""
    timestamp = timestamp or str(int(time.time()))
    signature = hmac.new(
        signing_key.encode(), f"{timestamp}{token}".encode(), hashlib.sha256
    ).hexdigest()
    return {"timestamp": timestamp, "token": token, "signature": signature}


def reset_replay_memory() -> None:
    """Clear the single-use token memory. For tests."""
    global _mailgun_tokens
    _mailgun_tokens = _SeenTokens()


def urlencoded(form: dict[str, str]) -> bytes:
    """Encode a form the way a provider would. Used by the tests."""
    return urlencode(form).encode()
