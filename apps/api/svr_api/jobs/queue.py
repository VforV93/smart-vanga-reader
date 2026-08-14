"""The API→worker handoff.

Workers are DigitalOcean App Platform *Worker* components — no HTTP
ingress — so the direction is inverted from the obvious one: the worker
long-polls ``GET /internal/jobs/next`` and the API answers from this
queue. That choice is what lets the registry, and therefore the whole
SSE fan-out, stay exactly as it was; the worker pushes progress back
through ``POST /internal/jobs/{id}/status``.

:class:`InMemoryQueue` is the MVP implementation. A ``ValkeyQueue``
satisfying the same protocol is the intended successor — ``BRPOP``
replaces the long-poll — and it is the single change that would let the
API run more than one instance. Until then:

    * queued jobs live in this process and are lost on restart (the
      registry already downgrades non-terminal jobs to
      ``failed(interrupted)`` on boot, so this is visible, not silent);
    * a job claimed by a worker that then dies stays in its current
      state until the API restarts — there is no visibility timeout.
      Valkey is where that belongs, not in a hand-rolled reaper.
"""

from __future__ import annotations

import asyncio
from collections import deque
from typing import Protocol

from svr_api.schemas import QueuedJob


class JobQueue(Protocol):
    async def put(self, job: QueuedJob) -> None:
        """Enqueue a job for the next available worker."""

    async def claim(self, timeout: float) -> QueuedJob | None:
        """Wait up to ``timeout`` seconds for a job. ``None`` on timeout."""

    def depth(self) -> int:
        """Jobs waiting to be claimed. Surfaced in logs / health output."""


class InMemoryQueue:
    """FIFO queue with an async blocking claim.

    A plain ``asyncio.Queue`` would almost do, but ``claim`` needs a
    bounded wait that leaves the queue untouched on timeout, so the
    long-poll can return 204 and the worker can immediately re-poll.
    """

    def __init__(self) -> None:
        self._items: deque[QueuedJob] = deque()
        self._cond = asyncio.Condition()

    async def put(self, job: QueuedJob) -> None:
        async with self._cond:
            self._items.append(job)
            self._cond.notify()

    async def claim(self, timeout: float) -> QueuedJob | None:
        async with self._cond:
            try:
                await asyncio.wait_for(
                    self._cond.wait_for(lambda: bool(self._items)), timeout
                )
            except (TimeoutError, asyncio.TimeoutError):
                return None
            return self._items.popleft()

    def depth(self) -> int:
        return len(self._items)
