"""Fresh submissions outrank the remaining batches of an open chapter.

A chapter opens on its first detection batch and fills in underneath the
reader afterwards, so the scarce thing is *first batches*. Without the
split, a second reader arriving mid-chapter waits out every remaining
batch of the first before their own chapter even opens.

The cost side matters as much: a hand-off makes the next worker rebuild
its scratch from storage, so it has to buy something. These tests pin
both halves — that it happens when fresh work is waiting, and that it
does not when nothing is.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from svr_api.jobs.queue import InMemoryQueue
from svr_api.jobs.registry import JobRegistry
from svr_api.schemas import JobState, QueuedJob
from svr_api.storage import LocalStorage

_URL = "https://mangakatana.com/manga/boku-no-hero-academia.551/c{}"


class TestLanes:
    async def test_fresh_work_is_claimed_before_continuations(self):
        q = InMemoryQueue()
        await q.put_continuation(QueuedJob(job_id="old", source_url="u", resume=True))
        await q.put(QueuedJob(job_id="new", source_url="u"))

        assert (await q.claim(1)).job_id == "new"
        assert (await q.claim(1)).job_id == "old"

    async def test_continuations_keep_their_own_order(self):
        q = InMemoryQueue()
        for i in "abc":
            await q.put_continuation(QueuedJob(job_id=i, source_url="u", resume=True))
        assert [(await q.claim(1)).job_id for _ in "abc"] == ["a", "b", "c"]

    async def test_depth_counts_both_lanes(self):
        q = InMemoryQueue()
        await q.put(QueuedJob(job_id="a", source_url="u"))
        await q.put_continuation(QueuedJob(job_id="b", source_url="u", resume=True))

        assert q.depth() == 2
        assert q.fresh_depth() == 1
        assert q.pending_ids() == {"a", "b"}

    async def test_a_waiting_claim_wakes_for_a_continuation(self):
        """Both lanes share one condition, so neither can sleep through work."""
        import asyncio

        q = InMemoryQueue()

        async def put_soon() -> None:
            await asyncio.sleep(0.05)
            await q.put_continuation(
                QueuedJob(job_id="late", source_url="u", resume=True)
            )

        asyncio.create_task(put_soon())
        claimed = await asyncio.wait_for(q.claim(timeout=5), timeout=2)
        assert claimed is not None and claimed.job_id == "late"


def _mid_chapter(api_client: TestClient, worker_auth: dict[str, str]) -> str:
    """A claimed chapter that has published batch 1 of 8."""
    job_id = api_client.post("/chapters", json={"url": _URL.format(1)}).json()["job_id"]
    api_client.get("/internal/jobs/next?wait=1", headers=worker_auth)
    api_client.post(
        f"/internal/jobs/{job_id}/status",
        headers=worker_auth,
        json={"state": "detecting", "message": "Detecting…"},
    )
    api_client.post(
        f"/internal/jobs/{job_id}/status",
        headers=worker_auth,
        json={
            "message": "Panelled 5 of 40 pages — batch 1 of 8.",
            "batches": {"current": 1, "total": 8},
        },
    )
    return job_id


def _batch(api_client, worker_auth, job_id: str, n: int, total: int = 8):
    return api_client.post(
        f"/internal/jobs/{job_id}/status",
        headers=worker_auth,
        json={
            "message": f"batch {n}",
            "batches": {"current": n, "total": total},
        },
    )


class TestHandOff:
    def test_a_waiting_submission_takes_the_worker(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        open_chapter = _mid_chapter(api_client, worker_auth)
        api_client.post("/chapters", json={"url": _URL.format(2)})  # someone arrives

        r = _batch(api_client, worker_auth, open_chapter, 2)

        assert r.json()["action"] == "hand_off"

    def test_the_rest_of_the_chapter_is_queued_as_a_continuation(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        open_chapter = _mid_chapter(api_client, worker_auth)
        api_client.post("/chapters", json={"url": _URL.format(2)})

        _batch(api_client, worker_auth, open_chapter, 2)

        queue = api_client.app.state.queue
        assert open_chapter in queue.pending_ids()
        # And behind the fresh work that displaced it, not in front.
        assert api_client.get(
            "/internal/jobs/next?wait=1", headers=worker_auth
        ).json()["job_id"] != open_chapter

    def test_the_continuation_says_resume(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        """Otherwise the worker re-fetches the chapter from the source."""
        open_chapter = _mid_chapter(api_client, worker_auth)
        api_client.post("/chapters", json={"url": _URL.format(2)})
        _batch(api_client, worker_auth, open_chapter, 2)

        api_client.get("/internal/jobs/next?wait=1", headers=worker_auth)  # the fresh one
        r = api_client.get("/internal/jobs/next?wait=1", headers=worker_auth)

        assert r.json()["job_id"] == open_chapter
        assert r.json()["resume"] is True

    def test_nothing_waiting_means_no_hand_off(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        """A hand-off costs a scratch rebuild. It has to buy something."""
        open_chapter = _mid_chapter(api_client, worker_auth)

        r = _batch(api_client, worker_auth, open_chapter, 2)

        assert r.json()["action"] == "continue"
        assert api_client.app.state.queue.depth() == 0

    def test_a_queued_continuation_does_not_trigger_another(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        """Only *fresh* work outranks; continuations do not displace each other."""
        open_chapter = _mid_chapter(api_client, worker_auth)
        api_client.portal.call(
            api_client.app.state.queue.put_continuation,
            QueuedJob(job_id="other", source_url="u", resume=True),
        )

        assert _batch(api_client, worker_auth, open_chapter, 2).json()["action"] == (
            "continue"
        )

    def test_a_mid_batch_heartbeat_is_not_a_boundary(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        """The stored counter still reads 1; only an explicit one counts.

        Handing off here would queue a continuation for work whose results
        are not published yet, and the batch would be redone.
        """
        open_chapter = _mid_chapter(api_client, worker_auth)
        api_client.post("/chapters", json={"url": _URL.format(2)})

        r = api_client.post(
            f"/internal/jobs/{open_chapter}/status",
            headers=worker_auth,
            json={"message": "Detecting page 9 of 40…",
                  "progress": {"current": 9, "total": 40}},
        )

        assert r.json()["action"] == "continue"

    def test_the_last_batch_is_never_handed_off(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        """`ready` is the next thing that happens; there is nothing to hand."""
        open_chapter = _mid_chapter(api_client, worker_auth)
        api_client.post("/chapters", json={"url": _URL.format(2)})

        r = _batch(api_client, worker_auth, open_chapter, 8, total=8)

        assert r.json()["action"] == "continue"

    def test_hand_offs_are_capped(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        """Without a cap a steady arrival of fresh work displaces one
        chapter forever, and it sits half-panelled under a live reader."""
        api_client.app.state.settings.max_handoffs_per_job = 2
        open_chapter = _mid_chapter(api_client, worker_auth)

        actions = []
        for n in (2, 3, 4):
            api_client.post("/chapters", json={"url": _URL.format(n + 10)})
            actions.append(_batch(api_client, worker_auth, open_chapter, n).json()["action"])

        assert actions == ["hand_off", "hand_off", "continue"]

    def test_a_dropped_job_stops_rather_than_handing_off(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        """Nobody is waiting, so there is nothing to hand on to."""
        open_chapter = _mid_chapter(api_client, worker_auth)
        api_client.post("/chapters", json={"url": _URL.format(2)})
        api_client.app.state.registry._last_interest[open_chapter] = 0.0

        r = _batch(api_client, worker_auth, open_chapter, 2)

        assert r.json()["action"] == "stop"
        assert open_chapter not in api_client.app.state.queue.pending_ids()


class TestReaperLeavesContinuationsAlone:
    """`detecting` no longer implies "owned by a live worker"."""

    @pytest.fixture
    def registry(self, tmp_path) -> JobRegistry:
        return JobRegistry(LocalStorage(tmp_path), tick_hz=100.0)

    async def _silent_detecting(self, registry: JobRegistry, job_id: str) -> None:
        await registry.create(
            job_id=job_id, source_url=_URL.format(1), pipeline_version="0.0.1"
        )
        await registry.update(job_id, state=JobState.detecting, message="working")
        status = registry.get(job_id)
        registry._jobs[job_id] = status.model_copy(
            update={"updated_at": datetime.now(timezone.utc) - timedelta(seconds=400)}
        )

    async def test_a_waiting_continuation_is_not_reaped(self, registry: JobRegistry):
        await self._silent_detecting(registry, "j1")

        assert await registry.reap_stale(180, {"j1"}) == []
        assert registry.get("j1").state == JobState.detecting

    async def test_a_silent_job_that_is_not_queued_still_is(
        self, registry: JobRegistry
    ):
        """The exclusion must not blunt the reaper for real dead workers."""
        await self._silent_detecting(registry, "j1")

        assert await registry.reap_stale(180, set()) == ["j1"]
        assert registry.get("j1").error.code == "interrupted"
