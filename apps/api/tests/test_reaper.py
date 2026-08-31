"""Tests for dropping jobs that nothing is going to finish.

Two sweeps, for two different absences. `reap_stale` catches a worker
that died holding a claim — the queue is in-process, so nothing else
notices; observed in production when a redeploy terminated the worker
mid-detection and the job sat in `detecting` for hours while the
replacement idled beside it. `abandon_idle_uploads` catches the
opposite, a client that stopped sending pages.

Either way the job is stuck non-terminal, and a non-terminal job is
still a cache hit, so re-submitting cannot recover it.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from svr_api.jobs.registry import JobRegistry
from svr_api.schemas import ChapterMeta, JobState
from svr_api.storage import LocalStorage


@pytest.fixture
def registry(tmp_path) -> JobRegistry:
    return JobRegistry(LocalStorage(tmp_path), tick_hz=100.0)


async def _seed(registry: JobRegistry, job_id: str, state: JobState) -> None:
    await registry.create(
        job_id=job_id,
        chapter=ChapterMeta(series="Test", chapter="1"),
        pipeline_version="0.0.1",
    )
    if state is not JobState.queued:
        await registry.update(job_id, state=state, message="working")


def _age(registry: JobRegistry, job_id: str, seconds: float) -> None:
    """Backdate updated_at to simulate silence."""
    status = registry.get(job_id)
    registry._jobs[job_id] = status.model_copy(
        update={"updated_at": datetime.now(timezone.utc) - timedelta(seconds=seconds)}
    )


class TestReapStale:
    async def test_silent_detecting_job_is_failed(self, registry: JobRegistry):
        await _seed(registry, "j1", JobState.detecting)
        _age(registry, "j1", 400)

        reaped = await registry.reap_stale(180, set())

        assert reaped == ["j1"]
        status = registry.get("j1")
        assert status.state == JobState.failed
        assert status.error.code == "interrupted"
        assert status.finished_at is not None

    async def test_a_downloading_job_is_not_this_reaper_s_business(
        self, registry: JobRegistry
    ):
        """Since the pivot it means "the browser is uploading pages".

        No worker has claimed it, so silence says nothing about a
        worker. `abandon_idle_uploads` owns this case, and reports it as
        `abandoned` rather than blaming a worker that was never there.
        """
        await _seed(registry, "j2", JobState.downloading)
        _age(registry, "j2", 400)
        assert await registry.reap_stale(180, set()) == []
        assert registry.get("j2").state == JobState.downloading

    async def test_recently_active_job_is_left_alone(self, registry: JobRegistry):
        """A working job reports progress; that is the whole signal."""
        await _seed(registry, "j3", JobState.detecting)
        _age(registry, "j3", 10)
        assert await registry.reap_stale(180, set()) == []
        assert registry.get("j3").state == JobState.detecting

    async def test_queued_jobs_are_never_reaped(self, registry: JobRegistry):
        """A queued job has no owner yet — waiting is not death.

        Behind a deep queue it can legitimately sit for far longer than
        the staleness threshold.
        """
        await _seed(registry, "j4", JobState.queued)
        _age(registry, "j4", 9999)
        assert await registry.reap_stale(180, set()) == []
        assert registry.get("j4").state == JobState.queued

    async def test_terminal_jobs_are_never_reaped(self, registry: JobRegistry):
        await _seed(registry, "j5", JobState.ready)
        _age(registry, "j5", 9999)
        assert await registry.reap_stale(180, set()) == []
        assert registry.get("j5").state == JobState.ready

    async def test_reaping_is_idempotent(self, registry: JobRegistry):
        await _seed(registry, "j6", JobState.detecting)
        _age(registry, "j6", 400)
        assert await registry.reap_stale(180, set()) == ["j6"]
        assert await registry.reap_stale(180, set()) == []  # already terminal

    async def test_reaped_job_notifies_sse_subscribers(self, registry: JobRegistry):
        """The point of failing it: watchers stop hanging."""
        import asyncio

        await _seed(registry, "j7", JobState.detecting)
        seen = []

        async def watch():
            async for s in registry.subscribe("j7"):
                seen.append(s.state)

        task = asyncio.create_task(watch())
        await asyncio.sleep(0)
        _age(registry, "j7", 400)
        await registry.reap_stale(180, set())
        await asyncio.wait_for(task, timeout=2)

        assert seen[-1] == JobState.failed


class TestAbandonIdleUploads:
    """The other way a job gets stuck: the *client* goes away.

    A job in `downloading` is waiting on PUTs from the browser that
    submitted it. Nothing else will ever finish it, and a non-terminal
    job is still a cache hit, so a closed tab would otherwise leave the
    chapter permanently unopenable for everyone.
    """

    async def test_an_idle_uploader_is_abandoned(self, registry: JobRegistry):
        await _seed(registry, "j1", JobState.downloading)
        registry._last_interest["j1"] = 0.0

        assert await registry.abandon_idle_uploads(45) == ["j1"]
        status = registry.get("j1")
        assert status.state == JobState.failed
        assert status.error.code == "abandoned"

    async def test_an_active_uploader_is_left_alone(self, registry: JobRegistry):
        """Every PUT touches the job, so a slow connection is presence."""
        await _seed(registry, "j2", JobState.downloading)
        registry.touch("j2")

        assert await registry.abandon_idle_uploads(45) == []
        assert registry.get("j2").state == JobState.downloading

    async def test_other_states_are_not_its_business(self, registry: JobRegistry):
        """A queued job is dropped at claim; a detecting one is preempted."""
        await _seed(registry, "j3", JobState.queued)
        await _seed(registry, "j4", JobState.detecting)
        registry._last_interest["j3"] = 0.0
        registry._last_interest["j4"] = 0.0

        assert await registry.abandon_idle_uploads(45) == []

    async def test_it_forgets_what_the_job_still_owed(self, registry: JobRegistry):
        """Those uploads can no longer complete anything."""
        await _seed(registry, "j5", JobState.downloading)
        registry.expect_uploads("j5", ["a" * 64, "b" * 64])
        registry._last_interest["j5"] = 0.0

        await registry.abandon_idle_uploads(45)

        assert "j5" not in registry._pending_uploads
