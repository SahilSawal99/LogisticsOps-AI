"""
Rate limits on the public chat.

Without them, a script posting to /api/chat in a loop could spend the model
allowance -- the only ceiling was an in-memory budget that reset on every
restart, which on Render's free plan is every wake.
"""

from __future__ import annotations

import pytest

from app.ratelimit import SlidingWindow, client_key


# --- the window --------------------------------------------------------- #

def test_the_window_allows_up_to_the_limit_then_refuses():
    w = SlidingWindow(limit=3, window=60)
    assert [w.hit("a", now=t).allowed for t in (0, 1, 2, 3)] == [True, True, True, False]


def test_the_window_reopens_as_old_events_age_out():
    w = SlidingWindow(limit=2, window=60)
    w.hit("a", now=0); w.hit("a", now=10)
    assert not w.hit("a", now=59).allowed
    assert w.hit("a", now=60).allowed  # the event at 0 has aged out


def test_retry_after_says_when_a_slot_frees():
    w = SlidingWindow(limit=1, window=60)
    w.hit("a", now=0)
    verdict = w.hit("a", now=20)
    assert not verdict.allowed
    assert 40 <= verdict.retry_after <= 41


def test_keys_are_counted_separately():
    w = SlidingWindow(limit=1, window=60)
    assert w.hit("a", now=0).allowed
    assert w.hit("b", now=0).allowed
    assert not w.hit("a", now=1).allowed


def test_a_limit_of_zero_means_off():
    w = SlidingWindow(limit=0, window=60)
    assert all(w.hit("a", now=t).allowed for t in range(100))


def test_memory_is_bounded():
    w = SlidingWindow(limit=5, window=60, max_keys=100)
    for i in range(1000):
        w.hit(f"k{i}", now=0)
    assert len(w._events) <= 100


# --- who the caller is ----------------------------------------------------- #

@pytest.mark.parametrize("xff,hops,expected", [
    # Through Netlify then Render: the visitor, then Netlify's address.
    ("203.0.113.7, 10.0.0.1", 2, "203.0.113.7"),
    # A caller who forges the header before Netlify: their forgery is to the
    # left of what Netlify appended, and ignored.
    ("6.6.6.6, 203.0.113.7, 10.0.0.1", 2, "203.0.113.7"),
    # Behind one proxy, the rightmost entry is the one it vouches for.
    ("6.6.6.6, 198.51.100.9", 1, "198.51.100.9"),
    # Fewer entries than hops: the rightmost, which the nearest proxy wrote.
    ("198.51.100.9", 2, "198.51.100.9"),
])
def test_the_client_is_the_address_the_trusted_proxies_vouch_for(xff, hops, expected):
    assert client_key(xff, "127.0.0.1", hops) == expected


def test_with_no_forwarded_header_the_peer_is_used():
    assert client_key(None, "192.0.2.4", 2) == "192.0.2.4"


# --- through the real endpoint -------------------------------------------- #

@pytest.fixture
def limits(monkeypatch):
    """Switch the limits on for one test, with small numbers."""
    from app.config import get_settings
    import app.main as main

    def set_limits(per_client=0, per_minute=0, per_day=0, hops=1):
        monkeypatch.setenv("CHAT_RATE_PER_CLIENT_PER_MINUTE", str(per_client))
        monkeypatch.setenv("CHAT_RATE_GLOBAL_PER_MINUTE", str(per_minute))
        monkeypatch.setenv("CHAT_RATE_GLOBAL_PER_DAY", str(per_day))
        monkeypatch.setenv("TRUSTED_PROXY_HOPS", str(hops))
        get_settings.cache_clear()
        main._chat_per_client._events.clear()

    yield set_limits
    main._chat_per_client._events.clear()
    for name in ("CHAT_RATE_PER_CLIENT_PER_MINUTE", "CHAT_RATE_GLOBAL_PER_MINUTE",
                 "CHAT_RATE_GLOBAL_PER_DAY"):
        monkeypatch.setenv(name, "0")
    get_settings.cache_clear()


def _post(client, ip="203.0.113.7", message="where is my parcel"):
    return client.post(
        "/api/chat", json={"message": message},
        headers={"X-Forwarded-For": f"{ip}, 10.0.0.1"},
    )


def test_one_caller_is_refused_past_their_limit(client, limits):
    limits(per_client=3, hops=2)
    codes = [_post(client).status_code for _ in range(5)]
    assert codes == [200, 200, 200, 429, 429]


def test_one_noisy_caller_does_not_lock_out_another(client, limits):
    limits(per_client=2, hops=2)
    for _ in range(4):
        _post(client, ip="203.0.113.7")
    assert _post(client, ip="198.51.100.20").status_code == 200


def test_a_refusal_is_honest_and_says_when_to_retry(client, limits):
    limits(per_client=1, hops=2)
    _post(client)
    refused = _post(client)
    assert refused.status_code == 429
    assert int(refused.headers["Retry-After"]) >= 1
    detail = refused.json()["detail"]
    assert "try again" in detail and "Nothing has been changed" in detail
    # It does not say which limit, so the shared ceiling cannot be probed.
    assert "global" not in detail.lower() and "per-client" not in detail.lower()


def test_the_global_ceiling_holds_whoever_the_caller_claims_to_be(client, limits):
    """
    A caller rotating forged addresses dodges the per-client limit. The global
    one counts stored messages, so it does not care who they claim to be.
    """
    import app.main as main

    async def already(seconds):
        return 60 if seconds == 60 else 0

    limits(per_minute=60, hops=2)
    original = main.chat_service.customer_messages_since
    main.chat_service.customer_messages_since = already
    try:
        assert _post(client, ip="1.1.1.1").status_code == 429
        assert _post(client, ip="2.2.2.2").status_code == 429
    finally:
        main.chat_service.customer_messages_since = original


def test_the_global_count_comes_from_stored_messages(client):
    """
    Restart-proof because it reads the database: a message posted shows up in
    the count without any in-memory tally.
    """
    import asyncio

    from app import db
    import app.main as main

    def count() -> int:
        # Counted on a loop of its own, with an engine of its own: an asyncpg
        # connection belongs to the loop that opened it, and the test client
        # runs the app on a different one. Reset either side so neither
        # inherits the other's pool.
        db.reset_for_tests()
        try:
            return asyncio.run(main.chat_service.customer_messages_since(60))
        finally:
            db.reset_for_tests()

    before = count()
    client.post("/api/chat", json={"message": "where is my parcel"})
    after = count()
    assert after == before + 1


def test_a_refused_turn_does_no_work(client, limits, monkeypatch):
    """Refused before the agent runs, so a flood costs no model calls."""
    import app.main as main

    limits(per_client=1, hops=2)
    _post(client)
    called = []
    original = main.chat_service.answer

    async def spy(*a, **k):
        called.append(1)
        return await original(*a, **k)

    monkeypatch.setattr(main.chat_service, "answer", spy)
    assert _post(client).status_code == 429
    assert called == []
