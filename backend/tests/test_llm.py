"""
The LLM client's reliability machinery.

Everything here runs against an httpx MockTransport, so the behaviour that only
shows up during an outage -- a 429 storm, a provider returning HTML, a timeout,
an empty choices array -- is tested on purpose rather than waited for in
production.

The client's contract in one line: it either returns a usable answer or raises
LLMUnavailable. It never returns something half-formed, and it never lets a
provider problem reach the caller as anything else.
"""

from __future__ import annotations

import json

import httpx
import pytest

from app.config import Settings
from app.llm import (
    CircuitBreaker,
    CostLedger,
    LLMBudgetExceeded,
    LLMClient,
    LLMCreditExhausted,
    LLMUnavailable,
    TTLCache,
    redact,
)


def _settings(**over) -> Settings:
    base = dict(
        openrouter_api_key="test-key-not-real",
        classifier_model="test/model",
        drafting_model="test/model",
        fallback_models="",
        llm_max_attempts=3,
        llm_backoff_base_seconds=0.0,
        llm_backoff_max_seconds=0.0,
        llm_cache_ttl_seconds=0.0,
        llm_budget_usd=0.0,
        model_prices_usd_per_mtok="test/model=1.00/2.00",
    )
    base.update(over)
    return Settings(**base)


def _ok_body(content: str = "hello", cost: float | None = None) -> dict:
    usage = {"prompt_tokens": 100, "completion_tokens": 50}
    if cost is not None:
        usage["cost"] = cost
    return {
        "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
        "usage": usage,
    }


def _client(handler, **over) -> LLMClient:
    """An LLMClient whose shared AsyncClient is backed by a mock transport."""
    settings = _settings(**over)
    client = LLMClient(settings)
    mock = httpx.AsyncClient(
        base_url=settings.openrouter_base_url,
        transport=httpx.MockTransport(handler),
    )

    async def _get_client():
        return mock

    client._get_client = _get_client  # type: ignore[method-assign]
    return client


async def _complete(client: LLMClient):
    return await client.complete(system="s", user="u", purpose="test")


# --------------------------------------------------------------------------- #
# Redaction
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize(
    "raw, must_not_contain, token",
    [
        ("email me at jess.oneill@example.com please", "jess.oneill@example.com", "<EMAIL>"),
        ("ring me on +44 7700 900123 today", "900123", "<PHONE>"),
        ("card 4111 1111 1111 1111 was charged", "4111", "<CARD>"),
        ("paid from GB29NWBK60161331926819 last week", "GB29NWBK60161331926819", "<IBAN>"),
    ],
)
def test_direct_identifiers_never_leave_the_process(raw, must_not_contain, token):
    out = redact(raw)
    assert must_not_contain not in out
    assert token in out


def test_redaction_keeps_the_sentence_readable():
    assert redact("you charged me twice on a@b.com") == "you charged me twice on <EMAIL>"


def test_redaction_leaves_ordinary_text_alone():
    text = "my parcel is nine days late and nobody will tell me why"
    assert redact(text) == text


# --------------------------------------------------------------------------- #
# Retries
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
async def test_a_transient_500_is_retried_and_then_succeeds():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(500, text="upstream exploded")
        return httpx.Response(200, json=_ok_body("recovered"))

    result = await _complete(_client(handler))
    assert result.content == "recovered"
    assert calls["n"] == 3


@pytest.mark.asyncio
async def test_a_429_is_retried():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, text="slow down", headers={"retry-after": "0"})
        return httpx.Response(200, json=_ok_body())

    await _complete(_client(handler))
    assert calls["n"] == 2


@pytest.mark.asyncio
async def test_a_400_is_not_retried_because_retrying_cannot_fix_it():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(400, text="bad model name")

    with pytest.raises(LLMUnavailable):
        await _complete(_client(handler))
    assert calls["n"] == 1, "a malformed request must not be retried"


@pytest.mark.asyncio
async def test_retries_are_bounded_and_then_it_gives_up():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(503, text="still down")

    with pytest.raises(LLMUnavailable):
        await _complete(_client(handler, llm_max_attempts=3))
    assert calls["n"] == 3


@pytest.mark.asyncio
async def test_a_timeout_is_retried_then_surfaces_as_llm_unavailable():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        raise httpx.ReadTimeout("too slow", request=request)

    with pytest.raises(LLMUnavailable):
        await _complete(_client(handler, llm_max_attempts=2))
    assert calls["n"] == 2


# --------------------------------------------------------------------------- #
# Malformed responses
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="<html>not json at all</html>"),
        httpx.Response(200, json={"choices": []}),
        httpx.Response(200, json={"nope": True}),
        httpx.Response(200, json={"choices": [{"message": {"content": ""}}]}),
    ],
)
async def test_a_malformed_body_never_reaches_the_caller(response):
    with pytest.raises(LLMUnavailable):
        await _complete(_client(lambda r: response, llm_max_attempts=1))


@pytest.mark.asyncio
async def test_an_error_object_in_a_200_body_is_treated_as_a_failure():
    body = {"error": {"message": "upstream model is down"}}
    with pytest.raises(LLMUnavailable):
        await _complete(_client(lambda r: httpx.Response(200, json=body), llm_max_attempts=1))


@pytest.mark.asyncio
async def test_truncation_is_reported_rather_than_hidden():
    body = {
        "choices": [{"message": {"content": "half a sen"}, "finish_reason": "length"}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 10},
    }
    result = await _complete(_client(lambda r: httpx.Response(200, json=body)))
    assert result.truncated, "a reply cut off at the limit must be flagged"


# --------------------------------------------------------------------------- #
# Credit exhaustion and failover
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
async def test_a_402_is_latched_so_it_is_discovered_once_not_per_ticket():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(402, text="Insufficient credits")

    client = _client(handler)
    for _ in range(5):
        with pytest.raises(LLMCreditExhausted):
            await _complete(client)
    assert calls["n"] == 1, "the provider should be asked once, not five times"


@pytest.mark.asyncio
async def test_it_fails_over_to_the_fallback_model_when_the_first_is_out_of_credit():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        model = json.loads(request.content)["model"]
        seen.append(model)
        if model == "test/model":
            return httpx.Response(402, text="Insufficient credits")
        return httpx.Response(200, json=_ok_body("from the fallback"))

    client = _client(handler, fallback_models="test/free")
    result = await _complete(client)
    assert result.content == "from the fallback"
    assert seen == ["test/model", "test/free"]


@pytest.mark.asyncio
async def test_a_rate_limit_that_resets_tomorrow_is_not_waited_out():
    """A per-day quota is not a burst; retrying it just burns time."""
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(
            429, text="Rate limit exceeded: free-models-per-day.",
        )

    with pytest.raises(LLMCreditExhausted):
        await _complete(_client(handler))
    assert calls["n"] == 1


# --------------------------------------------------------------------------- #
# Circuit breaker
# --------------------------------------------------------------------------- #

def test_the_circuit_opens_after_the_threshold_and_then_half_opens():
    breaker = CircuitBreaker(threshold=2, cooldown=0.0)
    assert breaker.state == "closed"
    breaker.check()

    breaker.on_failure()
    assert breaker.state == "closed", "one failure is not an outage"
    breaker.on_failure()
    # cooldown is 0, so it is immediately ready to probe again
    assert breaker.state == "half_open"

    breaker.on_success()
    assert breaker.state == "closed"


def test_an_open_circuit_refuses_calls_without_touching_the_network():
    breaker = CircuitBreaker(threshold=1, cooldown=60.0)
    breaker.on_failure()
    assert breaker.state == "open"
    with pytest.raises(LLMUnavailable):
        breaker.check()


@pytest.mark.asyncio
async def test_the_client_stops_calling_a_dead_provider():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(503, text="down")

    client = _client(handler, llm_max_attempts=1, llm_circuit_fail_threshold=2,
                     llm_circuit_cooldown_seconds=60.0)
    for _ in range(6):
        with pytest.raises(LLMUnavailable):
            await _complete(client)

    assert calls["n"] == 2, "the circuit should open and spare the provider"
    assert client.metrics()["circuit"]["state"] == "open"


# --------------------------------------------------------------------------- #
# Cache
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
async def test_an_identical_request_is_served_from_cache():
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, json=_ok_body("cached answer"))

    client = _client(handler, llm_cache_ttl_seconds=60.0)
    first = await _complete(client)
    second = await _complete(client)

    assert calls["n"] == 1
    assert first.content == second.content == "cached answer"
    assert second.cached
    assert client.metrics()["cache_hits"] == 1


@pytest.mark.asyncio
async def test_a_truncated_answer_is_never_cached():
    body = {
        "choices": [{"message": {"content": "cut off"}, "finish_reason": "length"}],
        "usage": {"prompt_tokens": 1, "completion_tokens": 1},
    }
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, json=body)

    client = _client(handler, llm_cache_ttl_seconds=60.0)
    await _complete(client)
    await _complete(client)
    assert calls["n"] == 2, "a broken answer must not be served for the whole TTL"


def test_the_cache_evicts_the_oldest_entry_past_its_limit():
    cache = TTLCache(max_entries=2, ttl_seconds=60.0)
    cache.put("a", 1)
    cache.put("b", 2)
    cache.put("c", 3)
    assert cache.get("a") is None
    assert cache.get("c") == 3


# --------------------------------------------------------------------------- #
# Cost ledger and budget
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
async def test_cost_is_taken_from_the_provider_when_it_reports_one():
    client = _client(lambda r: httpx.Response(200, json=_ok_body(cost=0.25)))
    await _complete(client)
    assert client.ledger.total_cost_usd == pytest.approx(0.25)


@pytest.mark.asyncio
async def test_cost_falls_back_to_the_price_table():
    """100 prompt + 50 completion tokens at $1/$2 per Mtok."""
    client = _client(lambda r: httpx.Response(200, json=_ok_body()))
    await _complete(client)
    expected = (100 / 1e6) * 1.00 + (50 / 1e6) * 2.00
    assert client.ledger.total_cost_usd == pytest.approx(expected)


@pytest.mark.asyncio
async def test_an_unpriced_model_is_reported_rather_than_guessed():
    client = _client(lambda r: httpx.Response(200, json=_ok_body()),
                     model_prices_usd_per_mtok="")
    await _complete(client)
    assert client.metrics()["unpriced_calls"] == 1
    assert client.ledger.total_cost_usd == 0.0


@pytest.mark.asyncio
async def test_the_budget_ceiling_stops_spending():
    client = _client(lambda r: httpx.Response(200, json=_ok_body(cost=0.60)),
                     llm_budget_usd=1.0)
    await _complete(client)
    await _complete(client)          # now at $1.20, over the ceiling
    with pytest.raises(LLMBudgetExceeded):
        await _complete(client)


def test_a_zero_budget_means_no_ceiling():
    assert not CostLedger(budget_usd=0.0).exhausted


def test_the_ledger_reports_percentiles_without_growing_forever():
    ledger = CostLedger()
    from app.llm import CallRecord
    for i in range(1500):
        ledger.record(CallRecord(model="m", purpose="p", prompt_tokens=1,
                                 completion_tokens=1, cost_usd=0.0, latency_ms=i,
                                 attempts=1))
    assert len(ledger._latencies_ms) <= 1000
    assert ledger.snapshot()["latency_ms"]["p95"] > 0


# --------------------------------------------------------------------------- #
# No key
# --------------------------------------------------------------------------- #

@pytest.mark.asyncio
async def test_with_no_key_it_refuses_before_touching_the_network():
    client = _client(lambda r: httpx.Response(200, json=_ok_body()), openrouter_api_key="")
    assert not client.enabled
    with pytest.raises(LLMUnavailable):
        await _complete(client)
