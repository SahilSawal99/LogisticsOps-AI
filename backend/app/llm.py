"""
The LLM client.

The system is designed to work with no LLM at all: rules classify, templates
reply, and every endpoint returns real results. The model is an enhancement, and
everything in this module is built so that losing it degrades quality instead of
breaking the service.

What "production" means here, concretely:

  pooled connections   one AsyncClient for the process, not one per call. The
                       previous version opened a fresh connection pool for every
                       classification, which is a TLS handshake per ticket.
  bounded retries      429/408/5xx and network errors are retried with
                       exponential backoff and jitter, honouring Retry-After.
                       4xx other than those is a bug in our request and is not
                       retried -- retrying it just wastes the budget.
  a circuit breaker    after N consecutive failures the client stops calling the
                       provider and fails fast for a cooldown. Without this, a
                       provider outage adds the full read timeout to every one of
                       2,000 tickets.
  a cost ledger        every call records prompt/completion tokens and the USD
                       they cost, so spend is observable instead of discovered on
                       the invoice.
  a budget ceiling     when cumulative spend passes it, calls are refused and the
                       agent falls back to rules. A runaway loop costs a few
                       dollars, not a few thousand.
  redaction            email addresses and phone numbers are stripped before the
                       text leaves the process. The provider does not need them
                       to classify a complaint.

It fails closed. Any error, timeout or unparseable response raises
`LLMUnavailable`, the caller keeps its deterministic result, and the reason is
recorded on the ticket. There is no bare `except: pass` anywhere in this module.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import random
import re
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx

from .config import Settings
from .schemas import Classification, IssueCategory

logger = logging.getLogger(__name__)


class LLMUnavailable(RuntimeError):
    """
    No key, the provider cannot be reached, or the answer was unusable.

    Callers treat this as "carry on without the model", never as a fatal error.
    """


class LLMBudgetExceeded(LLMUnavailable):
    """The process has spent its configured ceiling. Raised before any request."""


class LLMCircuitOpen(LLMUnavailable):
    """Too many consecutive provider failures; calls are paused."""


class LLMCreditExhausted(LLMUnavailable):
    """
    The provider account is out of credit (HTTP 402).

    Distinct from our own budget ceiling: this one is the upstream account, and
    no amount of waiting fixes it. The client latches it so 2,000 tickets do not
    each discover it separately.
    """


# --------------------------------------------------------------------------- #
# Redaction
# --------------------------------------------------------------------------- #
# Complaint bodies carry customer contact details. The model needs the meaning of
# the message, not the person's email address, so the identifiers are replaced
# before the text leaves this process. The replacements are stable tokens rather
# than deletions, so a sentence like "you charged me twice on <EMAIL>" still
# reads as a sentence.

_EMAIL_RE = re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b")
_PHONE_RE = re.compile(r"(?<!\w)(?:\+?\d[\d\s().-]{7,}\d)(?!\w)")
_CARD_RE = re.compile(r"\b(?:\d[ -]?){13,19}\b")
_IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{10,30}\b")


def redact(text: str) -> str:
    """Replace direct identifiers with stable placeholders. Order matters."""
    if not text:
        return text
    text = _EMAIL_RE.sub("<EMAIL>", text)
    text = _IBAN_RE.sub("<IBAN>", text)
    text = _CARD_RE.sub("<CARD>", text)
    text = _PHONE_RE.sub("<PHONE>", text)
    return text


# --------------------------------------------------------------------------- #
# Cost ledger
# --------------------------------------------------------------------------- #


@dataclass
class ChatResult:
    """
    One completion, with the metadata the caller needs to judge it.

    `finish_reason` matters: a reply cut off at the token limit reads like a
    short reply rather than a broken one, so the caller must be able to tell the
    difference. Returning the bare string hid that.
    """

    content: str
    finish_reason: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0
    cached: bool = False
    #: Which model in the failover chain actually answered. Not always the one
    #: that was asked for: `_chat()` walks `_chain()` on credit exhaustion, so
    #: a caller that reports `drafting_model` can be reporting a model that
    #: refused the request.
    model: str = ""

    @property
    def truncated(self) -> bool:
        return self.finish_reason == "length"


@dataclass
class CallRecord:
    """One provider call, as it will be reported on /api/metrics."""

    model: str
    purpose: str
    prompt_tokens: int
    completion_tokens: int
    cost_usd: float
    latency_ms: int
    attempts: int
    cached: bool = False
    ok: bool = True
    error: str | None = None
    priced: bool = True
    # Input tokens the provider served from its own prompt cache, as distinct
    # from `cached`, which means this whole call was answered from ours.
    provider_cached_tokens: int = 0


@dataclass
class CostLedger:
    """
    Cumulative spend and call statistics for the life of the process.

    Deliberately in-memory and per-process, like the ticket store: this is the
    honest scope of a single-process service. A multi-worker deployment needs a
    shared counter, and `store.py` and this class are the two places that say so.
    """

    budget_usd: float = 0.0
    total_cost_usd: float = 0.0
    calls: int = 0
    failed_calls: int = 0
    cache_hits: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    unpriced_calls: int = 0
    provider_cached_tokens: int = 0
    by_model: dict[str, dict[str, float]] = field(default_factory=dict)
    by_purpose: dict[str, int] = field(default_factory=dict)
    _latencies_ms: list[int] = field(default_factory=list)

    def record(self, rec: CallRecord) -> None:
        self.calls += 1
        self.by_purpose[rec.purpose] = self.by_purpose.get(rec.purpose, 0) + 1

        if rec.cached:
            self.cache_hits += 1
            return
        if not rec.ok:
            self.failed_calls += 1
            return

        self.total_cost_usd += rec.cost_usd
        self.prompt_tokens += rec.prompt_tokens
        self.completion_tokens += rec.completion_tokens
        self.provider_cached_tokens += rec.provider_cached_tokens
        if not rec.priced:
            self.unpriced_calls += 1

        bucket = self.by_model.setdefault(
            rec.model, {"calls": 0, "cost_usd": 0.0, "prompt_tokens": 0, "completion_tokens": 0}
        )
        bucket["calls"] += 1
        bucket["cost_usd"] = round(bucket["cost_usd"] + rec.cost_usd, 6)
        bucket["prompt_tokens"] += rec.prompt_tokens
        bucket["completion_tokens"] += rec.completion_tokens

        # Bounded: a long-running process must not grow a latency list forever.
        self._latencies_ms.append(rec.latency_ms)
        if len(self._latencies_ms) > 1000:
            del self._latencies_ms[: len(self._latencies_ms) - 1000]

    @property
    def exhausted(self) -> bool:
        return self.budget_usd > 0 and self.total_cost_usd >= self.budget_usd

    @property
    def remaining_usd(self) -> float:
        if self.budget_usd <= 0:
            return float("inf")
        return max(0.0, self.budget_usd - self.total_cost_usd)

    def _percentile(self, pct: float) -> int:
        if not self._latencies_ms:
            return 0
        ordered = sorted(self._latencies_ms)
        idx = min(len(ordered) - 1, int(round(pct / 100 * (len(ordered) - 1))))
        return ordered[idx]

    def snapshot(self) -> dict[str, Any]:
        return {
            "calls": self.calls,
            "failed_calls": self.failed_calls,
            "cache_hits": self.cache_hits,
            "cache_hit_rate": round(self.cache_hits / self.calls, 4) if self.calls else 0.0,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "provider_cached_tokens": self.provider_cached_tokens,
            "prompt_cache_hit_rate": (
                round(self.provider_cached_tokens / self.prompt_tokens, 4)
                if self.prompt_tokens else 0.0
            ),
            "total_cost_usd": round(self.total_cost_usd, 6),
            "budget_usd": self.budget_usd,
            "budget_remaining_usd": (
                None if self.budget_usd <= 0 else round(self.remaining_usd, 6)
            ),
            "budget_exhausted": self.exhausted,
            "unpriced_calls": self.unpriced_calls,
            "latency_ms": {"p50": self._percentile(50), "p95": self._percentile(95)},
            "by_model": self.by_model,
            "by_purpose": self.by_purpose,
        }


# --------------------------------------------------------------------------- #
# Circuit breaker
# --------------------------------------------------------------------------- #


class CircuitBreaker:
    """
    Three states, the standard shape.

    closed     calls go through
    open       calls fail immediately; entered after `threshold` consecutive
               failures, left after `cooldown` seconds
    half_open  one trial call is allowed; success closes the circuit, failure
               opens it again for another cooldown
    """

    def __init__(self, threshold: int, cooldown: float) -> None:
        self._threshold = max(1, threshold)
        self._cooldown = max(0.0, cooldown)
        self._failures = 0
        self._opened_at: float | None = None
        self._half_open_in_flight = False

    @property
    def state(self) -> Literal["closed", "open", "half_open"]:
        if self._opened_at is None:
            return "closed"
        if (time.monotonic() - self._opened_at) >= self._cooldown:
            return "half_open"
        return "open"

    def check(self) -> None:
        """Raise if the circuit will not admit a call right now."""
        state = self.state
        if state == "open":
            remaining = self._cooldown - (time.monotonic() - (self._opened_at or 0))
            raise LLMCircuitOpen(
                f"LLM circuit is open after {self._failures} consecutive failures; "
                f"retrying in {max(0.0, remaining):.1f}s"
            )
        if state == "half_open" and self._half_open_in_flight:
            raise LLMCircuitOpen("LLM circuit is half-open; a trial call is already running")
        if state == "half_open":
            self._half_open_in_flight = True

    def on_success(self) -> None:
        self._failures = 0
        self._opened_at = None
        self._half_open_in_flight = False

    def on_failure(self) -> None:
        self._half_open_in_flight = False
        self._failures += 1
        if self._failures >= self._threshold:
            self._opened_at = time.monotonic()

    def snapshot(self) -> dict[str, Any]:
        return {"state": self.state, "consecutive_failures": self._failures}


# --------------------------------------------------------------------------- #
# Response cache
# --------------------------------------------------------------------------- #


class TTLCache:
    """
    Small LRU with expiry, keyed on a hash of the exact request.

    This export contains genuine duplicate submissions -- the same customer
    chasing the same issue -- so identical prompts are common and a hit costs
    nothing. Keys are hashes, so no complaint text is held in the cache key.
    """

    def __init__(self, max_entries: int, ttl_seconds: float) -> None:
        self._max = max(1, max_entries)
        self._ttl = max(0.0, ttl_seconds)
        self._data: OrderedDict[str, tuple[float, Any]] = OrderedDict()

    def get(self, key: str) -> Any | None:
        if self._ttl <= 0:
            return None
        entry = self._data.get(key)
        if entry is None:
            return None
        stored_at, value = entry
        if (time.monotonic() - stored_at) > self._ttl:
            del self._data[key]
            return None
        self._data.move_to_end(key)
        return value

    def put(self, key: str, value: Any) -> None:
        if self._ttl <= 0:
            return
        self._data[key] = (time.monotonic(), value)
        self._data.move_to_end(key)
        while len(self._data) > self._max:
            self._data.popitem(last=False)

    def clear(self) -> None:
        self._data.clear()


# --------------------------------------------------------------------------- #
# Prompts
# --------------------------------------------------------------------------- #

_CLASSIFY_SYSTEM = """You triage delivery complaints for a logistics company.

Classify the customer's message into exactly one category:
- tracking_delay: the order is late or tracking has stopped updating
- missing_delivery: marked delivered but the customer never received it
- damaged_goods: it arrived broken, crushed, wet or otherwise unusable
- address_issue: wrong, incomplete or out-of-date delivery address
- billing: charges, double charges, refunds, fees, subscriptions
- not_a_complaint: thanks, feedback, spam, autoreplies, pre-sales questions

Reply with JSON only, no prose:
{"category": "<one of the above>", "confidence": <0.0-1.0>, "reason": "<at most 15 words>"}

If the message is genuinely unclear, give it a confidence below 0.4. Do not guess
confidently. The message may contain typos or be in a language other than English;
classify it on meaning. Contact details may appear as <EMAIL> or <PHONE>
placeholders; that is redaction, not part of the complaint."""

_VALID = {c.value for c in IssueCategory} - {IssueCategory.UNCLASSIFIED.value}

# Errors worth retrying. Everything else is our bug and retrying wastes budget.
_RETRY_STATUS = frozenset({408, 409, 425, 429, 500, 502, 503, 504, 529})


class LLMClient:
    """
    One instance per process. Call `aclose()` on shutdown.

    Every public method either returns a usable result or raises LLMUnavailable.
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._client: httpx.AsyncClient | None = None
        self._client_lock = asyncio.Lock()
        self._semaphore = asyncio.Semaphore(max(1, settings.llm_max_concurrency))
        self._breaker = CircuitBreaker(
            settings.llm_circuit_fail_threshold, settings.llm_circuit_cooldown_seconds
        )
        self._cache = TTLCache(settings.llm_cache_max_entries, settings.llm_cache_ttl_seconds)
        self.ledger = CostLedger(budget_usd=settings.llm_budget_usd)
        # Models the provider has refused for lack of credit (402). Latched per
        # model: a 402 on Claude says nothing about a free model, and nothing
        # but a credit top-up changes it, so there is no point rediscovering it
        # once per ticket. Reset by restarting the process, which is what
        # follows a top-up anyway.
        self._unusable: dict[str, str] = {}

    # -- lifecycle --------------------------------------------------------- #

    @property
    def enabled(self) -> bool:
        return self._settings.llm_enabled

    async def _get_client(self) -> httpx.AsyncClient:
        """Lazily build the shared client, once, even under concurrent callers."""
        if self._client is not None and not self._client.is_closed:
            return self._client
        async with self._client_lock:
            if self._client is not None and not self._client.is_closed:
                return self._client
            self._client = httpx.AsyncClient(
                base_url=self._settings.openrouter_base_url,
                timeout=httpx.Timeout(
                    self._settings.llm_read_timeout_seconds,
                    connect=self._settings.llm_connect_timeout_seconds,
                ),
                limits=httpx.Limits(
                    max_connections=self._settings.llm_max_concurrency * 2,
                    max_keepalive_connections=self._settings.llm_max_concurrency,
                ),
                headers={
                    "Content-Type": "application/json",
                    # OpenRouter attribution headers. No customer data here.
                    "X-Title": "Logistics Complaint Triage",
                    "HTTP-Referer": "https://localhost/logistics-triage",
                },
            )
            return self._client

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    # -- cost -------------------------------------------------------------- #

    def _price(self, model: str, prompt_tokens: int, completion_tokens: int) -> tuple[float, bool]:
        """USD for one call, and whether we had a price for the model at all."""
        rates = self._settings.model_prices.get(model)
        if rates is None:
            return 0.0, False
        per_in, per_out = rates
        cost = (prompt_tokens / 1_000_000) * per_in + (completion_tokens / 1_000_000) * per_out
        return cost, True

    # -- the call ---------------------------------------------------------- #

    @property
    def _all_models_refused(self) -> bool:
        """True only when every model we could try is out of credit."""
        every = {self._settings.classifier_model, self._settings.drafting_model}
        every |= set(self._settings.fallback_model_list)
        return bool(every) and every.issubset(self._unusable)

    def _chain(self, model: str) -> list[str]:
        """The preferred model, then the configured fallbacks, minus any the
        provider has already refused for lack of credit."""
        ordered = [model] + [
            m for m in self._settings.fallback_model_list if m != model
        ]
        usable = [m for m in ordered if m not in self._unusable]
        return usable or ordered[:1]  # keep one, so the error names a model

    async def _chat(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str,
        max_tokens: int,
        purpose: str,
        temperature: float = 0.0,
        response_format: dict[str, Any] | None = None,
    ) -> ChatResult:
        """Try the preferred model, then each fallback, on credit exhaustion."""
        if not self.enabled:
            raise LLMUnavailable("No OPENROUTER_API_KEY configured")

        chain = self._chain(model)
        last: Exception | None = None
        for candidate in chain:
            try:
                return await self._chat_once(
                    messages, model=candidate, max_tokens=max_tokens,
                    purpose=purpose, temperature=temperature,
                    response_format=response_format,
                )
            except LLMCreditExhausted as exc:
                last = exc
                if candidate is not chain[-1]:
                    logger.warning(
                        "%s refused for lack of credit; falling back to %s",
                        candidate, chain[chain.index(candidate) + 1],
                    )
                continue
        raise last or LLMUnavailable("no usable model")

    async def _chat_once(
        self,
        messages: list[dict[str, Any]],
        *,
        model: str,
        max_tokens: int,
        purpose: str,
        temperature: float = 0.0,
        response_format: dict[str, Any] | None = None,
    ) -> ChatResult:
        if model in self._unusable:
            raise LLMCreditExhausted(f"{model}: {self._unusable[model]}")
        if self.ledger.exhausted:
            raise LLMBudgetExceeded(
                f"LLM budget of ${self.ledger.budget_usd:.2f} is spent "
                f"(${self.ledger.total_cost_usd:.4f} used); running on rules only"
            )

        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if response_format is not None:
            payload["response_format"] = response_format
        if not self._settings.llm_reasoning_enabled:
            # Explicit: without this, a reasoning-capable model can spend the
            # whole completion budget thinking and return no content at all.
            payload["reasoning"] = {"enabled": False}

        cache_key = hashlib.sha256(
            json.dumps(payload, sort_keys=True, default=str).encode()
        ).hexdigest()

        cached = self._cache.get(cache_key)
        if cached is not None:
            self.ledger.record(
                CallRecord(model=model, purpose=purpose, prompt_tokens=0,
                           completion_tokens=0, cost_usd=0.0, latency_ms=0,
                           attempts=0, cached=True)
            )
            return ChatResult(**{**cached, "cached": True})

        self._breaker.check()

        client = await self._get_client()
        # The key is attached per-request, never stored on the shared client's
        # headers, so an accidental dump of the client does not print it.
        headers = {"Authorization": f"Bearer {self._settings.openrouter_api_key}"}

        started = time.perf_counter()
        last_error: Exception | None = None
        attempts = 0

        async with self._semaphore:
            for attempt in range(1, self._settings.llm_max_attempts + 1):
                attempts = attempt
                try:
                    response = await client.post(
                        "/chat/completions", headers=headers, json=payload
                    )
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    last_error = exc
                    if attempt == self._settings.llm_max_attempts:
                        break
                    await asyncio.sleep(self._backoff(attempt))
                    continue

                if response.status_code in _RETRY_STATUS:
                    last_error = LLMUnavailable(
                        f"provider returned {response.status_code}: {response.text[:200]}"
                    )
                    wait = self._retry_delay(response)
                    if wait is None:
                        # The limit does not reset within any sane retry window
                        # -- a per-day quota, not a burst. Sleeping cannot help,
                        # so treat the model as spent and let the chain fall
                        # through to the next one.
                        self._unusable[model] = (
                            f"rate limited until it resets: {response.text[:160]}"
                        )
                        self.ledger.record(
                            CallRecord(model=model, purpose=purpose, prompt_tokens=0,
                                       completion_tokens=0, cost_usd=0.0,
                                       latency_ms=int((time.perf_counter() - started) * 1000),
                                       attempts=attempt, ok=False, error="429 quota")
                        )
                        raise LLMCreditExhausted(
                            f"{model} is rate limited beyond the retry window: "
                            f"{response.text[:160]}"
                        )
                    if attempt == self._settings.llm_max_attempts:
                        break
                    await asyncio.sleep(wait)
                    continue

                if response.status_code >= 400:
                    # Our request is wrong (bad model name, bad key, too long).
                    # Retrying cannot fix it, so fail now and say why.
                    detail = response.text[:300]

                    if response.status_code == 402:
                        # Out of credit upstream. Latch it: every subsequent
                        # ticket would otherwise pay a round trip to learn the
                        # same thing. Not a circuit-breaker failure, because the
                        # provider is healthy -- the account is empty.
                        self._unusable[model] = detail
                        logger.error(
                            "OpenRouter refused %s for lack of credit; it will not "
                            "be tried again this process: %s", model, detail
                        )
                        self.ledger.record(
                            CallRecord(model=model, purpose=purpose, prompt_tokens=0,
                                       completion_tokens=0, cost_usd=0.0,
                                       latency_ms=int((time.perf_counter() - started) * 1000),
                                       attempts=attempt, ok=False, error="402 no credit")
                        )
                        raise LLMCreditExhausted(
                            f"{model} is out of credit: {detail}"
                        )

                    self._breaker.on_failure()
                    self.ledger.record(
                        CallRecord(model=model, purpose=purpose, prompt_tokens=0,
                                   completion_tokens=0, cost_usd=0.0,
                                   latency_ms=int((time.perf_counter() - started) * 1000),
                                   attempts=attempt, ok=False,
                                   error=f"{response.status_code}")
                    )
                    raise LLMUnavailable(
                        f"provider rejected the request ({response.status_code}): {detail}"
                    )

                # Success path.
                try:
                    data = response.json()
                except ValueError as exc:
                    last_error = LLMUnavailable(f"provider response was not JSON: {exc}")
                    break

                # OpenRouter reports upstream errors in a 200 body too.
                if isinstance(data.get("error"), dict):
                    last_error = LLMUnavailable(
                        f"provider error: {str(data['error'].get('message'))[:200]}"
                    )
                    if attempt == self._settings.llm_max_attempts:
                        break
                    await asyncio.sleep(self._backoff(attempt))
                    continue

                try:
                    choice = data["choices"][0]
                    content = choice["message"]["content"]
                except (KeyError, IndexError, TypeError) as exc:
                    last_error = LLMUnavailable(f"unexpected response shape: {exc}")
                    break
                finish_reason = choice.get("finish_reason")

                if not isinstance(content, str) or not content.strip():
                    last_error = LLMUnavailable("provider returned an empty message")
                    if attempt == self._settings.llm_max_attempts:
                        break
                    await asyncio.sleep(self._backoff(attempt))
                    continue

                usage = data.get("usage") or {}
                prompt_tokens = int(usage.get("prompt_tokens") or 0)
                completion_tokens = int(usage.get("completion_tokens") or 0)

                # OpenRouter reports what it actually charged. Prefer it over our
                # own table, which can only ever be a copy of a price that moves.
                details = usage.get("prompt_tokens_details") or {}
                cached_tokens = int(details.get("cached_tokens") or 0)

                reported = usage.get("cost")
                if isinstance(reported, (int, float)) and reported >= 0:
                    cost, priced = float(reported), True
                else:
                    cost, priced = self._price(model, prompt_tokens, completion_tokens)

                self._breaker.on_success()
                self.ledger.record(
                    CallRecord(
                        model=model, purpose=purpose,
                        prompt_tokens=prompt_tokens, completion_tokens=completion_tokens,
                        cost_usd=cost,
                        latency_ms=int((time.perf_counter() - started) * 1000),
                        attempts=attempt, priced=priced,
                        provider_cached_tokens=cached_tokens,
                    )
                )
                result = ChatResult(
                    content=content.strip(),
                    finish_reason=finish_reason,
                    prompt_tokens=prompt_tokens,
                    completion_tokens=completion_tokens,
                    cost_usd=cost,
                    model=model,
                )
                # Only cache a complete answer. Caching a truncated one would
                # serve the same broken reply for the whole TTL.
                if not result.truncated:
                    self._cache.put(cache_key, {
                        "content": result.content,
                        "finish_reason": result.finish_reason,
                        "prompt_tokens": prompt_tokens,
                        "completion_tokens": completion_tokens,
                        "model": model,
                        "cost_usd": cost,
                    })
                return result

        # Every attempt failed.
        self._breaker.on_failure()
        self.ledger.record(
            CallRecord(model=model, purpose=purpose, prompt_tokens=0, completion_tokens=0,
                       cost_usd=0.0,
                       latency_ms=int((time.perf_counter() - started) * 1000),
                       attempts=attempts, ok=False, error=str(last_error)[:200])
        )
        raise LLMUnavailable(
            f"{purpose} failed after {attempts} attempt(s): {last_error}"
        ) from last_error

    def _retry_delay(self, response: httpx.Response) -> float | None:
        """
        How long to wait before retrying this response, or None if waiting is
        hopeless.

        A free tier's per-day quota comes back as a 429 whose reset is hours
        away. Three exponential retries against that burn ten seconds to learn
        nothing, so the caller is told to give up on this model instead.
        """
        reset = response.headers.get("x-ratelimit-reset")
        if reset:
            try:
                # Epoch, in seconds or milliseconds depending on the provider.
                value = float(reset)
                if value > 1e11:
                    value /= 1000.0
                seconds = value - time.time()
                if seconds > self._settings.llm_backoff_max_seconds:
                    return None
                if seconds > 0:
                    return seconds
            except ValueError:
                pass

        retry_after = response.headers.get("retry-after")
        if retry_after:
            try:
                if float(retry_after) > self._settings.llm_backoff_max_seconds:
                    return None
            except ValueError:
                pass

        # A body that names a daily quota is not worth waiting out either.
        if "per-day" in response.text or "per day" in response.text:
            return None

        return self._backoff(1, retry_after)

    def _backoff(self, attempt: int, retry_after: str | None = None) -> float:
        """
        Exponential backoff with full jitter, bounded, honouring Retry-After.

        Full jitter rather than fixed delay: 2,000 tickets retrying in lockstep
        would hit the provider as a thundering herd and earn another 429.
        """
        if retry_after:
            try:
                return min(float(retry_after), self._settings.llm_backoff_max_seconds)
            except ValueError:
                pass
        ceiling = min(
            self._settings.llm_backoff_base_seconds * (2 ** (attempt - 1)),
            self._settings.llm_backoff_max_seconds,
        )
        return random.uniform(0.0, ceiling)

    # -- public API -------------------------------------------------------- #

    async def classify(self, text: str, subject: str | None = None) -> Classification:
        """
        Second-opinion classification for a ticket the rules could not place.

        Raises LLMUnavailable on any failure, so the caller keeps the rule result.
        """
        message = (
            f"Subject: {redact(subject or '(none)')}\n\n"
            f"Message:\n{redact(text[:4000])}"
        )
        result = await self._chat(
            [
                {"role": "system", "content": _CLASSIFY_SYSTEM},
                {"role": "user", "content": message},
            ],
            model=self._settings.classifier_model,
            max_tokens=400,
            purpose="classify",
            response_format={"type": "json_object"},
        )
        if result.truncated:
            raise LLMUnavailable("classification was cut off at the token limit")

        parsed = _extract_json(result.content)

        category = str(parsed.get("category", "")).strip().lower()
        if category not in _VALID:
            raise LLMUnavailable(f"Category outside the allowed set: {category!r}")

        try:
            confidence = float(parsed.get("confidence", 0.0))
        except (TypeError, ValueError):
            confidence = 0.0
        confidence = max(0.0, min(1.0, confidence))

        reason = str(parsed.get("reason", ""))[:120]
        return Classification(
            category=IssueCategory(category),
            confidence=confidence,
            severity=0.0,  # severity stays with the deterministic rules
            matched_signals=[f"llm: {reason}"] if reason else ["llm"],
            method="llm",
        )

    async def complete(
        self,
        *,
        system: str,
        user: str,
        purpose: str,
        cacheable_prefix: str | None = None,
        model: str | None = None,
        max_tokens: int | None = None,
        temperature: float = 0.2,
    ) -> ChatResult:
        """
        Free-text completion, used for reply drafting.

        `cacheable_prefix` is the part of the user turn that is identical on
        every call -- the static context, the worked examples and the
        guardrails. It is sent as its own content block marked
        `cache_control: ephemeral`, so the provider can serve it from its
        prompt cache instead of charging full input rate for it on each of
        2,000 tickets.

        Caching is a request, not a guarantee: Anthropic only caches a prefix
        above a minimum length (1,024 tokens, 2,048 on the smaller models). A
        prefix below that is simply billed normally, with no error, so asking
        costs nothing when it does not apply.
        """
        if cacheable_prefix:
            user_content: Any = [
                {
                    "type": "text",
                    "text": cacheable_prefix,
                    "cache_control": {"type": "ephemeral"},
                },
                {"type": "text", "text": user},
            ]
        else:
            user_content = user

        return await self._chat(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": user_content},
            ],
            model=model or self._settings.drafting_model,
            max_tokens=max_tokens or self._settings.llm_max_tokens,
            purpose=purpose,
            temperature=temperature,
        )

    # -- observability ----------------------------------------------------- #

    def metrics(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "classifier_model": self._settings.classifier_model,
            "drafting_model": self._settings.drafting_model,
            "drafting_enabled": self._settings.llm_drafting_enabled and self.enabled,
            "circuit": self._breaker.snapshot(),
            "provider_credit_exhausted": self._all_models_refused,
            "models_out_of_credit": sorted(self._unusable),
            "fallback_models": self._settings.fallback_model_list,
            **self.ledger.snapshot(),
        }


def _extract_json(raw: str) -> dict[str, Any]:
    """
    Parse a JSON object out of a model response.

    Models sometimes wrap JSON in a fence or add a sentence around it, so the
    outermost object is taken rather than assuming the whole string parses.
    """
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```[a-zA-Z]*\n?", "", text)
        text = re.sub(r"\n?```$", "", text).strip()

    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if not match:
            raise LLMUnavailable(f"No JSON object in response: {raw[:120]!r}") from None
        try:
            parsed = json.loads(match.group(0))
        except json.JSONDecodeError as exc:
            raise LLMUnavailable(f"Malformed JSON: {exc}") from exc

    if not isinstance(parsed, dict):
        raise LLMUnavailable(f"Expected a JSON object, got {type(parsed).__name__}")
    return parsed
