"""Tests for reaping jobs whose worker died holding a claim.

The queue is in-process, so nothing else notices. Observed in
production: a redeploy terminated the worker mid-detection and the job
sat in `detecting` for hours while the replacement worker idled beside
it. Re-submitting could not recover it either, because a non-terminal
job is still a cache hit.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from svr_api.jobs.registry import JobRegistry
from svr_api.schemas import JobState
from svr_api.storage import LocalStorage

_URL = "https://mangakatana.com/manga/boku-no-hero-academia.551/c{}"


@pytest.fixture
def registry(tmp_path) -> JobRegistry:
    return JobRegistry(LocalStorage(tmp_path), tick_hz=100.0)


async def _seed(registry: JobRegistry, job_id: str, state: JobState) -> None:
    await registry.create(
        job_id=job_id,
        source_url=_URL.format(1),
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

    async def test_silent_downloading_job_is_failed(self, registry: JobRegistry):
        await _seed(registry, "j2", JobState.downloading)
        _age(registry, "j2", 400)
        assert await registry.reap_stale(180, set()) == ["j2"]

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


class TestRecoveryAfterReaping:
    """The user-facing half: a stranded chapter must become submittable."""

    def test_resubmitting_a_reaped_chapter_rebuilds_it(
        self, api_client: TestClient
    ):
        """Reaping alone is not recovery — the chapter must be readable.

        §4.9 returns failed jobs as-is so a genuine failure is not blindly
        re-run. An interrupted job never reached a verdict, so that
        reasoning does not apply; left cached it would be permanently
        unreadable, since the error card offers no retry either.
        """
        import asyncio

        r = api_client.post("/chapters", json={"url": _URL.format(1)})
        job_id = r.json()["job_id"]
        registry: JobRegistry = api_client.app.state.registry

        # Worker claims it, then dies.
        asyncio.run(registry.update(job_id, state=JobState.detecting, message="…"))
        _age(registry, job_id, 400)
        assert asyncio.run(registry.reap_stale(180, set())) == [job_id]

        again = api_client.post("/chapters", json={"url": _URL.format(1)})
        assert again.status_code == 202, "should rebuild, not return the corpse"
        assert again.json()["state"] == "queued"

    def test_a_genuine_failure_is_still_not_retried(self, api_client: TestClient):
        """The §4.9 guarantee must survive the interrupted carve-out."""
        import asyncio

        from svr_api.schemas import JobError

        r = api_client.post("/chapters", json={"url": _URL.format(3)})
        job_id = r.json()["job_id"]
        registry: JobRegistry = api_client.app.state.registry
        asyncio.run(
            registry.update(
                job_id,
                state=JobState.failed,
                message="no such chapter",
                error=JobError(code="chapter_not_found", message="no such chapter"),
            )
        )
        again = api_client.post("/chapters", json={"url": _URL.format(3)})
        assert again.status_code == 200
        assert again.json()["error"]["code"] == "chapter_not_found"

    def test_an_unreaped_stuck_job_would_block_forever(
        self, api_client: TestClient
    ):
        """Documents why the reaper is necessary, not just tidy.

        Without it the job stays non-terminal, and a non-terminal job is
        returned as a cache hit — so the chapter can never be retried.
        """
        import asyncio

        r = api_client.post("/chapters", json={"url": _URL.format(2)})
        job_id = r.json()["job_id"]
        registry: JobRegistry = api_client.app.state.registry
        asyncio.run(registry.update(job_id, state=JobState.detecting, message="…"))
        _age(registry, job_id, 9999)

        # No reap: still a cache hit on a job nobody is working on.
        again = api_client.post("/chapters", json={"url": _URL.format(2)})
        assert again.status_code == 200
        assert again.json()["state"] == "detecting"


class TestDiscardIsComplete:
    """Forgetting a job in memory alone is not forgetting it."""

    def test_discarded_job_does_not_resurrect_from_storage(
        self, api_client: TestClient
    ):
        """fetch() re-hydrates from status.json, so eviction must be durable.

        Dropping only the in-memory entry left the next request free to
        read the same corpse back out of storage.
        """
        import asyncio

        r = api_client.post("/chapters", json={"url": _URL.format(4)})
        job_id = r.json()["job_id"]
        registry: JobRegistry = api_client.app.state.registry
        asyncio.run(registry.update(job_id, state=JobState.detecting, message="…"))
        _age(registry, job_id, 400)
        asyncio.run(registry.reap_stale(180, set()))

        api_client.post("/chapters", json={"url": _URL.format(4)})  # triggers rebuild

        # A fresh lookup must not find the interrupted status again.
        assert asyncio.run(registry.fetch(job_id)).state == JobState.queued

    def test_rebuild_can_recreate_the_same_job_id(self, api_client: TestClient):
        """create() rejects a job whose status.json still exists.

        Job ids are a hash of the URL, so a rebuild reuses the id — the
        durable copy has to be gone or creation raises.
        """
        import asyncio

        r = api_client.post("/chapters", json={"url": _URL.format(5)})
        job_id = r.json()["job_id"]
        registry: JobRegistry = api_client.app.state.registry
        asyncio.run(registry.update(job_id, state=JobState.detecting, message="…"))
        _age(registry, job_id, 400)
        asyncio.run(registry.reap_stale(180, set()))

        again = api_client.post("/chapters", json={"url": _URL.format(5)})
        assert again.status_code == 202
        assert again.json()["job_id"] == job_id
