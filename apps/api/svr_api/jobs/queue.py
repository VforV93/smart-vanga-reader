"""The API→worker handoff.

Workers are DigitalOcean App Platform *Worker* components — no HTTP
ingress — so the direction is inverted from the obvious one: the worker
long-polls ``GET /internal/jobs/next`` and the API answers from this
queue. That choice is what lets the registry, and therefore the whole
SSE fan-out, stay exactly as it was; the worker pushes progress back
through ``POST /internal/jobs/{id}/status``.

**Two lanes, because the units of work are not equally urgent.** What a
reader waits for is the *first* detection batch: the chapter opens on it
and fills in underneath them afterwards (see
:mod:`svr_worker.pipeline`). So a fresh submission — download plus batch
one — outranks the remaining batches of a chapter someone is already
reading, and ``claim`` drains ``fresh`` before ``continuations``.
Without that split, a second reader arriving mid-chapter waits out every
remaining batch of the first before their own chapter even opens.

Continuations are enqueued by the API when it tells a working worker to
hand the rest of a chapter back (``POST /internal/jobs/{id}/status``),
and only when there is fresh work waiting to justify it.

:class:`InMemoryQueue` is the MVP implementation. A ``ValkeyQueue``
satisfying the same protocol is the intended successor — a ``BLPOP``
over both lane keys, which is natively priority-ordered, replaces the
long-poll — and it is the single change that would let the API run more
than one instance. Until then:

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
        """Enqueue a fresh submission. Outranks every continuation."""

    async def put_continuation(self, job: QueuedJob) -> None:
        """Enqueue the rest of a chapter that is already openable."""

    async def claim(self, timeout: float) -> QueuedJob | None:
        """Wait up to ``timeout`` seconds for a job. ``None`` on timeout."""

    def depth(self) -> int:
        """Jobs waiting to be claimed. Surfaced in logs / health output."""

    def fresh_depth(self) -> int:
        """Fresh submissions waiting. Non-zero is what justifies a hand-off."""

    def pending_ids(self) -> set[str]:
        """Ids waiting in either lane, so the reaper can leave them alone."""


class InMemoryQueue:
    """Two-lane FIFO with an async blocking claim.

    A plain ``asyncio.Queue`` would almost do, but ``claim`` needs a
    bounded wait that leaves the queue untouched on timeout, so the
    long-poll can return 204 and the worker can immediately re-poll.

    Both lanes share one condition: a waiter has to wake for work in
    either, and which one it takes is decided when it wakes rather than
    when it went to sleep.
    """

    def __init__(self) -> None:
        self._fresh: deque[QueuedJob] = deque()
        self._continuations: deque[QueuedJob] = deque()
        self._cond = asyncio.Condition()

    async def put(self, job: QueuedJob) -> None:
        async with self._cond:
            self._fresh.append(job)
            self._cond.notify()

    async def put_continuation(self, job: QueuedJob) -> None:
        async with self._cond:
            self._continuations.append(job)
            self._cond.notify()

    async def claim(self, timeout: float) -> QueuedJob | None:
        async with self._cond:
            try:
                await asyncio.wait_for(
                    self._cond.wait_for(
                        lambda: bool(self._fresh or self._continuations)
                    ),
                    timeout,
                )
            except (TimeoutError, asyncio.TimeoutError):
                return None
            lane = self._fresh or self._continuations
            return lane.popleft()

    def depth(self) -> int:
        return len(self._fresh) + len(self._continuations)

    def fresh_depth(self) -> int:
        return len(self._fresh)

    def pending_ids(self) -> set[str]:
        return {job.job_id for job in (*self._fresh, *self._continuations)}
