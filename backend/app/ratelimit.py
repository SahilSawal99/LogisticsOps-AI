"""
Rate limits on the public chat.

/api/chat needs no credentials -- it is the customer's front door -- and every
turn can call the model. With no limit, a script could post in a loop and spend
the OpenRouter key's allowance or credit, leaving real customers with template
replies. The only ceiling was `LLM_BUDGET_USD`, held in memory, which resets
whenever the process restarts; on Render's free plan that is every wake.

Two layers, because they protect against different things:

**Global ceilings, counted in the database.** Customer messages in the last
minute and the last day, across everyone. These cannot be dodged: they do not
depend on who the caller claims to be, and they survive a restart because the
messages are already stored. This is what actually bounds spend.

**A per-client ceiling, in memory.** So one caller cannot use up the shared
allowance for everyone else. Best effort, and honest about it: the client is
identified by the address in X-Forwarded-For that `TRUSTED_PROXY_HOPS` points
at. Through the Netlify proxy that is the visitor. But the backend's own URL is
public too, and someone calling it directly can put any address they like in
that header -- so a determined caller can dodge this layer. They still meet the
global one.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass


@dataclass(frozen=True)
class Verdict:
    allowed: bool
    #: Seconds until a request would be allowed again. 0 when allowed.
    retry_after: int = 0
    #: Which limit refused it, for the log. Never shown to the caller.
    limit: str = ""


class SlidingWindow:
    """
    At most `limit` events per `window` seconds, per key.

    In memory and per process. This service runs one worker on purpose (see
    the Dockerfile), so per-process is per-service. Memory is bounded: keys
    with no events left in the window are dropped as they are seen, and the
    whole table is cleared if it grows past `max_keys`.
    """

    def __init__(self, limit: int, window: float, *, max_keys: int = 10_000) -> None:
        self.limit = limit
        self.window = window
        self.max_keys = max_keys
        self._events: dict[str, deque[float]] = {}

    def hit(self, key: str, now: float | None = None) -> Verdict:
        if self.limit <= 0:
            return Verdict(True)
        now = time.monotonic() if now is None else now
        events = self._events.get(key)
        if events is None:
            if len(self._events) >= self.max_keys:
                self._events.clear()
            events = self._events[key] = deque()
        while events and now - events[0] >= self.window:
            events.popleft()
        if len(events) >= self.limit:
            wait = int(self.window - (now - events[0])) + 1
            return Verdict(False, max(wait, 1), "per-client")
        events.append(now)
        return Verdict(True)


def client_key(forwarded_for: str | None, peer: str | None, hops: int) -> str:
    """
    The caller's address, as far as the trusted proxies can vouch for it.

    Each proxy appends the address it received the request from, so the
    entry `hops` from the right is the one the outermost trusted proxy saw.
    Everything to its left was supplied by the caller and is not trusted.
    With fewer entries than that, the rightmost is used: it was appended by
    the nearest proxy, so the caller cannot have chosen it.
    """
    entries = [e.strip() for e in (forwarded_for or "").split(",") if e.strip()]
    if hops > 0 and entries:
        return entries[-hops] if len(entries) >= hops else entries[-1]
    return peer or "unknown"
