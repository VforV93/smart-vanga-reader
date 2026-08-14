"""Per-client submission limiting.

The app is publicly reachable and one submission costs minutes of CPU
plus a chapter's worth of storage. Without a limit, the in-memory job
queue is the soft target: it is unbounded, so anyone can enqueue
thousands of jobs that sit in RAM while legitimate submissions wait
behind them. Storage is not the pressure point — the single worker is
slow enough that filling the bucket would take months — but queue depth
and CPU are.

An in-process token bucket is the right shape here *because* the API is
pinned to one instance (the queue lives in its memory too). If that ever
changes, this and the queue move to the same shared store.
"""

from __future__ import annotations

import time
from collections import OrderedDict

from fastapi import Request

# Cap the number of tracked clients so the limiter cannot itself become
# the memory leak it exists to prevent. Least-recently-seen is dropped;
# a returning client simply starts with a full bucket.
_MAX_TRACKED_CLIENTS = 10_000


def client_ip(request: Request, trusted_hops: int) -> str:
    """Best available identity for the caller.

    ``X-Forwarded-For`` grows left-to-right as it crosses proxies, and a
    client can put anything in the leftmost position — so the trustworthy
    entry is counted from the *right*, one per proxy we sit behind.
    Taking the leftmost value (the common shortcut) would let anyone
    reset their own limit with a forged header.
    """
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        hops = [h.strip() for h in forwarded.split(",") if h.strip()]
        if hops:
            index = max(0, len(hops) - max(1, trusted_hops))
            return hops[index]
    return request.client.host if request.client else "unknown"


class TokenBucket:
    """Fixed capacity, refilled continuously at ``rate`` tokens/second.

    Bursts up to ``capacity`` are allowed — pasting three chapters at
    once is normal use, and a strict interval limit would reject it.
    """

    __slots__ = ("tokens", "updated")

    def __init__(self, capacity: float) -> None:
        self.tokens = capacity
        self.updated = time.monotonic()

    def take(self, *, capacity: float, rate: float) -> bool:
        now = time.monotonic()
        self.tokens = min(capacity, self.tokens + (now - self.updated) * rate)
        self.updated = now
        if self.tokens < 1.0:
            return False
        self.tokens -= 1.0
        return True


class RateLimiter:
    def __init__(self, *, capacity: int, per_seconds: float) -> None:
        self._capacity = float(capacity)
        self._rate = capacity / per_seconds if per_seconds > 0 else float("inf")
        self._buckets: OrderedDict[str, TokenBucket] = OrderedDict()

    def allow(self, key: str) -> bool:
        bucket = self._buckets.get(key)
        if bucket is None:
            bucket = TokenBucket(self._capacity)
            self._buckets[key] = bucket
            if len(self._buckets) > _MAX_TRACKED_CLIENTS:
                self._buckets.popitem(last=False)
        else:
            self._buckets.move_to_end(key)
        return bucket.take(capacity=self._capacity, rate=self._rate)

    def retry_after(self) -> int:
        """Seconds until one token is available, for the Retry-After header."""
        return max(1, int(1.0 / self._rate)) if self._rate else 1
