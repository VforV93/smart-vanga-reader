"""Job registry — in-memory ``JobStatus`` cache with disk persistence
and SSE fan-out (§4.4 of docs/webapp-architecture.md).

Design notes:
    * The registry is a single-process object; every API worker must
      share the same instance. We rely on FastAPI's app.state for that.
    * All state mutations go through :meth:`update`. Direct callers
      never touch the in-memory dict, so we can enforce invariants
      (updated_at bump, terminal ⇒ finished_at, atomic disk writes,
      throttled SSE broadcasts) in one place.
    * ``status.json`` is written atomically via ``tempfile → os.replace``.
      A crash mid-write leaves the previous version intact.
    * SSE broadcasts are throttled to ``tick_hz`` for *progress-only*
      updates. Every state transition is broadcast immediately.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections import defaultdict
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from svr_api.schemas import (
    TERMINAL_STATES,
    JobError,
    JobState,
    JobStatus,
    ModelInfo,
)

logger = logging.getLogger(__name__)


class JobAlreadyExistsError(Exception):
    """Raised when :meth:`JobRegistry.create` is called for a job that
    already has an entry (either in memory or on disk)."""


class JobRegistry:
    def __init__(self, data_dir: Path, *, tick_hz: float = 2.0) -> None:
        self._data_dir = data_dir
        self._jobs_dir = data_dir / "jobs"
        self._jobs: dict[str, JobStatus] = {}
        self._subs: dict[str, list[asyncio.Queue[JobStatus | None]]] = defaultdict(list)
        self._locks: dict[str, asyncio.Lock] = {}
        self._last_broadcast: dict[str, float] = {}
        self._min_interval = 1.0 / max(tick_hz, 0.01)
        self.create_lock = asyncio.Lock()  # public: guards submit critical section

    # ── Paths ────────────────────────────────────────────────────

    def job_dir(self, job_id: str) -> Path:
        return self._jobs_dir / job_id

    def status_path(self, job_id: str) -> Path:
        return self.job_dir(job_id) / "status.json"

    def error_log_path(self, job_id: str) -> Path:
        return self.job_dir(job_id) / "error.log"

    # ── Lookups ──────────────────────────────────────────────────

    def __contains__(self, job_id: str) -> bool:
        return job_id in self._jobs

    def get(self, job_id: str) -> JobStatus | None:
        return self._jobs.get(job_id)

    # ── Mutations ────────────────────────────────────────────────

    async def create(
        self,
        *,
        job_id: str,
        source_url: str,
        model: ModelInfo,
        pipeline_version: str,
    ) -> JobStatus:
        """Create a fresh job entry (folder + status.json + in-memory).

        Callers should hold :attr:`create_lock` around the existence
        check + this call so two concurrent POSTs for the same URL don't
        race. Raises :class:`JobAlreadyExistsError` on collision.
        """
        if job_id in self._jobs or self.status_path(job_id).exists():
            raise JobAlreadyExistsError(job_id)

        async with self._get_lock(job_id):
            now = datetime.now(timezone.utc)
            status = JobStatus(
                job_id=job_id,
                state=JobState.queued,
                message="Starting…",
                source_url=source_url,
                created_at=now,
                updated_at=now,
                state_started_at=now,
                model=model,
                pipeline_version=pipeline_version,
            )
            self.job_dir(job_id).mkdir(parents=True, exist_ok=True)
            self._jobs[job_id] = status
            self._write_status(status)
            return status

    async def update(self, job_id: str, **updates: Any) -> JobStatus:
        """Apply ``updates`` to the job's status, persist, broadcast.

        Automatically bumps ``updated_at``. When the transition takes
        the job into a terminal state, sets ``finished_at`` and closes
        the SSE stream to current subscribers.

        SSE broadcast is throttled: state transitions always fire; pure
        progress ticks are coalesced to at most ``tick_hz``/sec.
        """
        async with self._get_lock(job_id):
            current = self._jobs.get(job_id)
            if current is None:
                raise KeyError(job_id)

            now = datetime.now(timezone.utc)
            merged: dict[str, Any] = {"updated_at": now, **updates}

            state_changed = (
                "state" in updates and updates["state"] != current.state
            )
            if state_changed:
                # Roll the previous state's elapsed time into the accumulator
                # and reset the state-start timestamp for the new phase.
                if current.state_started_at is not None:
                    prev_ms = int(
                        (now - current.state_started_at).total_seconds() * 1000
                    )
                    merged["state_durations_ms"] = {
                        **current.state_durations_ms,
                        current.state.value: prev_ms,
                    }
                merged["state_started_at"] = now
                if updates["state"] in TERMINAL_STATES:
                    merged.setdefault("finished_at", now)

            new = current.model_copy(update=merged)
            self._jobs[job_id] = new
            self._write_status(new)

            should_broadcast = state_changed or (
                time.monotonic()
                - self._last_broadcast.get(job_id, 0.0)
                >= self._min_interval
            )
            if should_broadcast:
                self._last_broadcast[job_id] = time.monotonic()
                await self._broadcast(job_id, new)

            return new

    async def write_error_log(self, job_id: str, text: str) -> None:
        """Persist the full exception trace next to ``status.json``.

        Runs the blocking write on a worker thread — even short syncs
        can add up when many subscribers are competing for the loop.
        """
        path = self.error_log_path(job_id)
        await asyncio.to_thread(path.write_text, text)

    # ── SSE ──────────────────────────────────────────────────────

    async def subscribe(self, job_id: str) -> AsyncIterator[JobStatus]:
        """Yield the current status immediately, then every subsequent
        update until the job reaches a terminal state.

        Registering the queue under the per-job lock guarantees we
        cannot miss an update that races with the initial snapshot.
        """
        async with self._get_lock(job_id):
            current = self._jobs.get(job_id)
            if current is None:
                raise KeyError(job_id)
            if current.state in TERMINAL_STATES:
                queue: asyncio.Queue[JobStatus | None] | None = None
            else:
                queue = asyncio.Queue()
                self._subs[job_id].append(queue)

        yield current
        if queue is None:
            return

        try:
            while True:
                item = await queue.get()
                if item is None:
                    return
                yield item
                if item.state in TERMINAL_STATES:
                    return
        finally:
            try:
                self._subs[job_id].remove(queue)
            except ValueError:
                pass

    async def _broadcast(self, job_id: str, status: JobStatus) -> None:
        for q in list(self._subs[job_id]):
            await q.put(status)
        if status.state in TERMINAL_STATES:
            for q in list(self._subs[job_id]):
                await q.put(None)
            self._subs[job_id].clear()

    # ── Startup ──────────────────────────────────────────────────

    def load_from_disk(self) -> None:
        """Populate in-memory state from ``data/jobs/*/status.json``.

        Any job persisted in a non-terminal state is downgraded to
        ``failed(interrupted)`` — see §4.11. Called synchronously at
        server startup (before any request can hit the registry), so
        no lock is required.
        """
        if not self._jobs_dir.exists():
            return
        for job_dir in self._jobs_dir.iterdir():
            if not job_dir.is_dir():
                continue
            path = job_dir / "status.json"
            if not path.exists():
                continue
            try:
                status = JobStatus.model_validate_json(path.read_text())
            except Exception as e:
                logger.warning("registry.load.parse_error path=%s err=%s", path, e)
                continue
            if status.state not in TERMINAL_STATES:
                now = datetime.now(timezone.utc)
                # Freeze whatever phase the job was in when the server
                # crashed, so the FE can still show the partial timeline.
                durations = dict(status.state_durations_ms)
                if status.state_started_at is not None:
                    durations[status.state.value] = int(
                        (now - status.state_started_at).total_seconds() * 1000
                    )
                status = status.model_copy(
                    update={
                        "state": JobState.failed,
                        "message": "Interrupted by server restart.",
                        "error": JobError(
                            code="interrupted",
                            message="Server restarted while this job was running.",
                        ),
                        "finished_at": now,
                        "updated_at": now,
                        "state_started_at": now,
                        "state_durations_ms": durations,
                    }
                )
                self._write_status(status)
            self._jobs[status.job_id] = status

    # ── internals ────────────────────────────────────────────────

    def _get_lock(self, job_id: str) -> asyncio.Lock:
        lock = self._locks.get(job_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[job_id] = lock
        return lock

    def _write_status(self, status: JobStatus) -> None:
        path = self.status_path(status.job_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(status.model_dump_json(indent=2))
        os.replace(tmp, path)
