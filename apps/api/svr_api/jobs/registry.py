"""Job registry — in-memory ``JobStatus`` cache backed by a
:class:`~svr_api.storage.Storage`, with SSE fan-out (§4.4 of
docs/webapp-architecture.md).

Design notes:
    * The registry is a single-process object; every API worker must
      share the same instance. We rely on FastAPI's app.state for that.
    * All state mutations go through :meth:`update`. Direct callers
      never touch the in-memory dict, so we can enforce invariants
      (updated_at bump, terminal ⇒ finished_at, durable writes,
      throttled SSE broadcasts) in one place.
    * Persistence goes through ``Storage``, which may be a network
      round-trip to Spaces. Every write is therefore off-loaded to a
      worker thread — a blocking PUT inside the per-job lock would stall
      the event loop for every other job's SSE stream.
    * Persistence is throttled on the same schedule as SSE broadcasts:
      state transitions always write, pure progress ticks coalesce to
      ``tick_hz``. Progress is ephemeral by design (a job caught mid-
      flight by a restart is failed as ``interrupted`` regardless), and
      the unthrottled alternative is one billable PUT per downloaded page.
"""

from __future__ import annotations

import asyncio
import time
from collections import defaultdict
from collections.abc import AsyncIterator, Collection
from datetime import datetime, timezone
from typing import Any

import structlog

from svr_api.jobs import keys
from svr_api.schemas import (
    CLAIMED_STATES,
    TERMINAL_STATES,
    ChapterMeta,
    JobError,
    JobState,
    JobStatus,
    QueuedJob,
)
from svr_api.storage import Storage

logger = structlog.get_logger(__name__)


class JobAlreadyExistsError(Exception):
    """Raised when :meth:`JobRegistry.create` is called for a job that
    already has an entry (either in memory or in storage)."""


class JobRegistry:
    def __init__(self, storage: Storage, *, tick_hz: float = 2.0) -> None:
        self._storage = storage
        self._jobs: dict[str, JobStatus] = {}
        self._subs: dict[str, list[asyncio.Queue[JobStatus | None]]] = defaultdict(list)
        self._locks: dict[str, asyncio.Lock] = {}
        self._last_broadcast: dict[str, float] = {}
        # Monotonic timestamp of the last request that showed a client
        # still cares about this job. Deliberately not a JobStatus field:
        # the reader re-fetches an incomplete manifest every 2.5s, and
        # routing that through update() would mean a Spaces PUT and an
        # SSE broadcast per poll per reader.
        self._last_interest: dict[str, float] = {}
        # How many times this job has been asked to give the rest of its
        # chapter back. Capped, or a chapter could be displaced forever
        # by a steady arrival of fresh work and never fill in.
        self._handoffs: dict[str, int] = {}
        # Page hashes a submitting client still owes before the job can
        # be queued. In memory only, and deliberately: a process
        # replacement mid-upload already fails the job (it is
        # non-terminal with no manifest, so `load_from_storage` marks it
        # `interrupted`), and the client resubmits.
        self._pending_uploads: dict[str, set[str]] = {}
        self._min_interval = 1.0 / max(tick_hz, 0.01)
        self.create_lock = asyncio.Lock()  # public: guards submit critical section

    @property
    def storage(self) -> Storage:
        return self._storage

    # ── Lookups ──────────────────────────────────────────────────

    def __contains__(self, job_id: str) -> bool:
        return job_id in self._jobs

    def get(self, job_id: str) -> JobStatus | None:
        """In-memory lookup only. Use :meth:`fetch` from request handlers."""
        return self._jobs.get(job_id)

    async def fetch(self, job_id: str) -> JobStatus | None:
        """Look up a job, falling back to storage on an in-memory miss.

        The fallback is what lets a restarted API answer for a job it
        never queued itself — the durable ``status.json`` outlives the
        process that wrote it. Hydrates the cache on a hit so repeat
        polls (and the SSE stream) stay in-process.
        """
        cached = self._jobs.get(job_id)
        if cached is not None:
            return cached
        status = await asyncio.to_thread(self._read_status, job_id)
        if status is not None:
            self._jobs[job_id] = status
        return status

    # ── Mutations ────────────────────────────────────────────────

    async def create(
        self,
        *,
        job_id: str,
        chapter: ChapterMeta | None,
        pipeline_version: str,
    ) -> JobStatus:
        """Create a fresh job entry (in-memory + durable ``status.json``).

        Callers should hold :attr:`create_lock` around the existence
        check + this call so two concurrent submissions of the same
        chapter don't race. Raises :class:`JobAlreadyExistsError` on
        collision.
        """
        if job_id in self._jobs or await asyncio.to_thread(
            self._storage.exists, keys.status_key(job_id)
        ):
            raise JobAlreadyExistsError(job_id)

        async with self._get_lock(job_id):
            now = datetime.now(timezone.utc)
            status = JobStatus(
                job_id=job_id,
                state=JobState.queued,
                message="Starting…",
                chapter=chapter,
                created_at=now,
                updated_at=now,
                state_started_at=now,
                pipeline_version=pipeline_version,
            )
            self._jobs[job_id] = status
            # Without this a brand-new job has no timestamp at all, and
            # is_abandoned would have to guess about the very jobs whose
            # submitter is still on the page.
            self._last_interest[job_id] = time.monotonic()
            await asyncio.to_thread(self._write_status, status)
            return status

    async def update(self, job_id: str, **updates: Any) -> JobStatus:
        """Apply ``updates`` to the job's status, persist, broadcast.

        Automatically bumps ``updated_at``. When the transition takes
        the job into a terminal state, sets ``finished_at`` and closes
        the SSE stream to current subscribers.

        Persistence and SSE broadcast share one throttle: state
        transitions always fire; pure progress ticks are coalesced to at
        most ``tick_hz``/sec.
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

            should_flush = state_changed or (
                time.monotonic()
                - self._last_broadcast.get(job_id, 0.0)
                >= self._min_interval
            )
            if should_flush:
                self._last_broadcast[job_id] = time.monotonic()
                await asyncio.to_thread(self._write_status, new)
                await self._broadcast(job_id, new)

            return new

    async def reap_stale(
        self, max_silence_seconds: float, queued_ids: Collection[str]
    ) -> list[str]:
        """Fail jobs whose worker stopped reporting. Returns the ids reaped.

        Only ``detecting`` is considered: it is the one state a worker
        that has claimed the job sets, so silence there means the worker
        is gone. ``queued`` is excluded on purpose — a queued job
        legitimately has no owner yet and may wait a long time behind a
        deep queue — and so is ``downloading``, which since the pivot
        means "the browser is uploading pages" and belongs to
        :meth:`abandon_idle_uploads` instead.

        ``queued_ids`` is what is waiting in the queue right now, and
        exists because hand-offs broke the "``detecting`` implies owned"
        assumption above: a chapter that gave its remaining batches back
        keeps that state while its continuation sits in the low lane with
        no owner and nothing reporting. Reaping one would fail a chapter
        the reader is happily part-way through.

        This closes the gap the in-memory queue leaves open: a worker
        killed mid-job (a redeploy is the common case, since the
        outgoing container can be terminated holding a claim) would
        otherwise leave the job in a non-terminal state forever, with no
        visibility timeout to notice. The worker's per-page progress is
        what makes the silence meaningful — without it, a long
        detection phase is indistinguishable from a dead worker.
        """
        now = datetime.now(timezone.utc)
        waiting = set(queued_ids)
        stale = [
            status.job_id
            for status in list(self._jobs.values())
            if status.state in CLAIMED_STATES
            and status.job_id not in waiting
            and (now - status.updated_at).total_seconds() > max_silence_seconds
        ]
        for job_id in stale:
            logger.warning(
                "registry.reap",
                job_id=job_id,
                silent_for_s=round((now - self._jobs[job_id].updated_at).total_seconds()),
            )
            await self.update(
                job_id,
                state=JobState.failed,
                message="The worker processing this chapter stopped responding.",
                error=JobError(
                    code="interrupted",
                    message="Processing was interrupted; submit the chapter again.",
                ),
                progress=None,
            )
        return stale

    async def abandon_idle_uploads(self, max_idle_seconds: float) -> list[str]:
        """Drop jobs whose submitter stopped uploading. Returns the ids.

        The mirror of :meth:`reap_stale`, for the phase no worker owns.
        A job in ``downloading`` is waiting on ``PUT``s from the browser
        that submitted it, and every one of those touches the job — so
        silence here means the tab was closed, the archive was too big
        for the connection, or the person changed their mind. Left
        alone, the job would sit non-terminal forever, holding a cache
        entry that a returning reader could never get past.

        ``abandoned`` rather than ``interrupted`` because it is
        retryable and blames the right side: nothing broke, nobody is
        waiting. Re-submitting the same chapter rebuilds it.
        """
        stalled = [
            status.job_id
            for status in list(self._jobs.values())
            if status.state is JobState.downloading
            and self.is_abandoned(status.job_id, max_idle_seconds)
        ]
        for job_id in stalled:
            logger.info("registry.upload_abandoned", job_id=job_id)
            await self.abandon(job_id)
        return stalled

    # ── Pending uploads ──────────────────────────────────────────

    def expect_uploads(self, job_id: str, page_hashes: Collection[str]) -> None:
        """Record the pages a client must send before the job can queue."""
        self._pending_uploads[job_id] = set(page_hashes)

    def record_upload(self, job_id: str, page_hash: str) -> bool:
        """Mark one page durable. ``True`` iff it completed the chapter.

        The test and the claim happen in one synchronous step on
        purpose. A browser uploads several pages at once, so two ``PUT``
        handlers can both be one page short when they start; an ``await``
        between "is anything still missing?" and "then it's mine to
        queue" is all it takes for both to enqueue the same chapter.
        There is no await here, so the event loop cannot interleave, and
        exactly one caller sees ``True``.
        """
        outstanding = self._pending_uploads.get(job_id)
        if outstanding is None:
            return False
        outstanding.discard(page_hash)
        if outstanding:
            return False
        return self._pending_uploads.pop(job_id, None) is not None

    # ── Interest tracking ────────────────────────────────────────

    def touch(self, job_id: str) -> None:
        """Record that a client just asked about this job.

        Called from the handlers a live client actually hits: the status
        snapshot, the SSE subscribe/unsubscribe, and the manifest poll.
        Cheap by design — see ``_last_interest``.
        """
        self._last_interest[job_id] = time.monotonic()

    def is_abandoned(self, job_id: str, max_idle_seconds: float) -> bool:
        """Whether nothing has shown interest in this job recently.

        A live SSE subscriber is presence in its own right, whatever the
        timestamp says: the connection is held open for the whole wait,
        so a reader parked on the status card touches nothing after the
        initial subscribe. Only once that connection is gone does the
        idle clock mean anything — which is why :meth:`subscribe` touches
        on the way *out* as well as on the way in.

        A job with no recorded interest at all is treated as present.
        That happens when the process was replaced between submission and
        claim, and guessing the other way would drop a job a real reader
        is waiting on to save one chapter of CPU.
        """
        if self._subs.get(job_id):
            return False
        last = self._last_interest.get(job_id)
        if last is None:
            return False
        return time.monotonic() - last > max_idle_seconds

    # ── Hand-off accounting ──────────────────────────────────────

    def handoffs(self, job_id: str) -> int:
        """How many times this job has given its remaining batches back."""
        return self._handoffs.get(job_id, 0)

    def record_handoff(self, job_id: str) -> None:
        self._handoffs[job_id] = self.handoffs(job_id) + 1

    async def resume(self, job_id: str) -> JobStatus:
        """Bring a dropped chapter back for a reader who returned.

        The inverse of :meth:`abandon`, and only meaningful for a job
        whose artifacts survived — the caller checks that. Everything
        already detected stays where it is; the continuation derives what
        is left from the predictions in storage, so there is no cursor to
        restore here.

        The hand-off budget resets. It bounds how often *one reading
        session* can be displaced, and this is a new one.
        """
        self._handoffs.pop(job_id, None)
        self.touch(job_id)
        return await self.update(
            job_id,
            state=JobState.detecting,
            message="Picking this chapter back up…",
            error=None,
            finished_at=None,
            progress=None,
        )

    async def abandon(self, job_id: str) -> JobStatus:
        """Drop a job nobody is waiting for. Returns the failed status.

        Terminal, so the entry stops being a cache hit that a returning
        reader could never escape — ``chapters._is_reusable`` rebuilds on
        this code rather than replaying it.

        Used at three moments: a queued job skipped at claim, a running
        one preempted when it reports progress, and a submission whose
        client stopped uploading. The status comes back because the
        second of those *is* the worker's response, and it is the only
        way to tell a running worker to stop.
        """
        # Anything it still owed is moot: the job is terminal, so its
        # uploads can no longer complete it.
        self._pending_uploads.pop(job_id, None)
        return await self.update(
            job_id,
            state=JobState.failed,
            message="Nobody was waiting for this chapter, so it was skipped.",
            error=JobError(
                code="abandoned",
                message=(
                    "This chapter was closed before it finished processing. "
                    "Open it again to rebuild it."
                ),
            ),
            progress=None,
        )

    def evict(self, job_id: str) -> None:
        """Forget a job whose artifacts are gone from storage.

        The in-memory cache outlives the objects it describes: anything
        that removes a job's artifacts (a retention sweep, a manual
        delete) leaves this process still reporting ``ready`` for a
        chapter that no longer exists, and every manifest request 500s
        until a restart. Evicting makes the job simply absent again, so
        re-submitting the URL rebuilds it instead of hitting a cache
        entry that can never be satisfied.
        """
        self._jobs.pop(job_id, None)
        self._locks.pop(job_id, None)
        self._last_broadcast.pop(job_id, None)
        self._last_interest.pop(job_id, None)
        self._handoffs.pop(job_id, None)
        self._pending_uploads.pop(job_id, None)

    async def write_error_log(self, job_id: str, text: str) -> None:
        """Persist the full exception trace next to ``status.json``."""
        await asyncio.to_thread(
            self._storage.put_bytes,
            keys.error_log_key(job_id),
            text.encode(),
            "text/plain; charset=utf-8",
        )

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

        # The try must open *before* the first yield, not after it. A
        # client that disconnects while the generator is suspended there
        # gets GeneratorExit raised at that yield, and a `finally` placed
        # any later never runs: the queue stays in `_subs` forever, every
        # broadcast pushes into a queue nobody reads, and — since a live
        # subscriber counts as presence — the job can never be judged
        # abandoned again.
        try:
            yield current
            if queue is None:
                return
            while True:
                item = await queue.get()
                if item is None:
                    return
                yield item
                if item.state in TERMINAL_STATES:
                    return
        finally:
            if queue is not None:
                # Start the idle clock from when this client left, not
                # from whenever it last made a plain request. The home
                # page closes its stream the moment it navigates into the
                # reader, and the iframe needs time to boot before it
                # polls the manifest — without this touch that handover
                # looks like abandonment.
                self.touch(job_id)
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

    def load_from_storage(self) -> list[QueuedJob]:
        """Populate in-memory state from every ``jobs/*/status.json``.

        Returns the jobs that should be re-queued as continuations.
        Called synchronously at startup, before any request can hit the
        registry, so no lock is required.

        A non-terminal job means the process died holding it. Historically
        all of those were downgraded to ``failed(interrupted)`` (§4.11),
        which was right when the queue was the only record of in-flight
        work. It stopped being right once chapters could be handed off:
        a chapter someone is *reading* now spends part of its life queued
        with no owner, and a redeploy would kill it along with every batch
        already panelled.

        So a job that published a manifest is handed back to the queue
        instead — storage is the durable record, and the continuation
        re-derives its position from it. Anything that never published has
        nothing to resume from and is downgraded as before.

        Interest is seeded for what is re-queued, so a chapter nobody
        comes back to is dropped on the normal schedule (§4.16) rather
        than running to completion for an empty room.
        """
        resumable: list[QueuedJob] = []
        for key in self._storage.list_prefix(keys.JOBS_ROOT):
            job_id = keys.job_id_from_status_key(key)
            if job_id is None:
                continue
            status = self._read_status(job_id)
            if status is None:
                continue
            if status.state not in TERMINAL_STATES and self._storage.exists(
                keys.manifest_key(job_id)
            ):
                logger.info("registry.resumable", job_id=job_id)
                self._last_interest[job_id] = time.monotonic()
                self._jobs[job_id] = status
                resumable.append(QueuedJob(job_id=job_id, resume=True))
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
        return resumable

    # ── internals ────────────────────────────────────────────────

    def _get_lock(self, job_id: str) -> asyncio.Lock:
        lock = self._locks.get(job_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[job_id] = lock
        return lock

    def _read_status(self, job_id: str) -> JobStatus | None:
        """Blocking read of one ``status.json``. ``None`` if absent or
        unparseable — a corrupt artifact must not take the server down."""
        try:
            raw = self._storage.get_bytes(keys.status_key(job_id))
        except KeyError:
            return None
        except Exception as e:
            logger.warning("registry.read.error", job_id=job_id, error=str(e))
            return None
        try:
            return JobStatus.model_validate_json(raw)
        except Exception as e:
            logger.warning("registry.load.parse_error", job_id=job_id, error=str(e))
            return None

    def _write_status(self, status: JobStatus) -> None:
        self._storage.put_bytes(
            keys.status_key(status.job_id),
            status.model_dump_json(indent=2).encode(),
            "application/json",
        )
