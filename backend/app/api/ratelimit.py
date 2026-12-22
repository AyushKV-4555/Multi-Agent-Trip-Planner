"""Per-client sliding-window rate limit for the endpoints that cost LLM calls or bookings.

In-memory, so it's per process: enough for one container. Several replicas would move this to
Redis (same interface). Keyed by the client address; behind a proxy, configure the proxy to
pass the real address (uvicorn --forwarded-allow-ips) rather than trusting headers here.
"""

import time
from collections import deque


class RateLimiter:
    def __init__(self, limit: int, window_seconds: float = 60.0) -> None:
        self.limit = limit
        self.window = window_seconds
        self._hits: dict[str, deque[float]] = {}

    def check(self, key: str, now: float | None = None) -> float | None:
        """Record a hit. Returns None if allowed, else seconds until the next one is."""
        if self.limit <= 0:
            return None
        now = time.monotonic() if now is None else now
        q = self._hits.setdefault(key, deque())
        while q and q[0] <= now - self.window:
            q.popleft()
        if len(q) >= self.limit:
            return round(q[0] + self.window - now, 1)
        q.append(now)
        if len(self._hits) > 10_000:  # forget idle clients
            for k in [k for k, v in self._hits.items() if not v]:
                del self._hits[k]
        return None
