"""Tests for skipping jobs whose reader left before they were claimed.

The mirror image of test_reaper.py. That one catches a job whose *worker*
went away; this one catches a job whose *reader* went away while it was
still queued. Both exist because a chapter costs minutes of the worker's
only CPU, so one nobody has open is not merely wasted work — it is what
queues the next reader behind it.
"""

from __future__ import annotations

import time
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


async def _seed(registry: JobRegistry, job_id: str) -> None:
    await registry.create(
        job_id=job_id,
        source_url=_URL.format(1),
        pipeline_version="0.0.1",
    )


def _idle_for(registry: JobRegistry, job_id: str, seconds: float) -> None:
    """Backdate last interest to simulate a client that stopped asking."""
    registry._last_interest[job_id] = time.monotonic() - seconds


class TestIsAbandoned:
    async def test_fresh_job_is_not_abandoned(self, registry: JobRegistry):
        """create() seeds the timestamp — otherwise every new job looks idle."""
        await _seed(registry, "j1")
        assert registry.is_abandoned("j1", 90) is False

    async def test_idle_job_past_the_threshold_is_abandoned(
        self, registry: JobRegistry
    ):
        await _seed(registry, "j1")
        _idle_for(registry, "j1", 200)
        assert registry.is_abandoned("j1", 90) is True

    async def test_idle_job_under_the_threshold_is_not(self, registry: JobRegistry):
        await _seed(registry, "j1")
        _idle_for(registry, "j1", 30)
        assert registry.is_abandoned("j1", 90) is False

    async def test_live_subscriber_outranks_the_clock(self, registry: JobRegistry):
        """A held-open SSE stream is presence, whatever the timestamp says.

        The submitter parked on the status card touches nothing after the
        initial subscribe, and may legitimately wait out a deep queue.
        """
        await _seed(registry, "j1")
        stream = registry.subscribe("j1")
        await stream.__anext__()  # registers the subscriber queue
        _idle_for(registry, "j1", 5000)

        assert registry.is_abandoned("j1", 90) is False

        await stream.aclose()

    async def test_closing_the_stream_unregisters_the_subscriber(
        self, registry: JobRegistry
    ):
        """The load-bearing half, asserted on its own.

        Everything else keys on ``_subs`` emptying when a client goes
        away — a leaked subscriber means no job is ever judged
        abandoned and the whole mechanism is a silent no-op. Asserting
        only ``is_abandoned`` here would not catch that: a live
        subscriber and a fresh touch both answer False.
        """
        await _seed(registry, "j1")
        stream = registry.subscribe("j1")
        await stream.__anext__()
        assert registry._subs.get("j1"), "expected a registered subscriber"

        await stream.aclose()

        assert not registry._subs.get("j1")

    async def test_closing_the_stream_restarts_the_clock(self, registry: JobRegistry):
        """The handover from the home page to the reader must survive.

        home.tsx closes its stream the moment it navigates into the
        reader, and the iframe needs time to boot before it polls the
        manifest. Touching on the way out is what keeps that gap from
        looking like abandonment.
        """
        await _seed(registry, "j1")
        stream = registry.subscribe("j1")
        await stream.__anext__()
        _idle_for(registry, "j1", 5000)

        await stream.aclose()

        # Both, and in this order: the subscriber is gone, so the clock is
        # what answers — and the clock was restarted by the close itself.
        assert not registry._subs.get("j1")
        assert registry.is_abandoned("j1", 90) is False

    async def test_unknown_job_is_not_abandoned(self, registry: JobRegistry):
        """Fails open: dropping a job a real reader waits on is worse."""
        assert registry.is_abandoned("never-seen", 90) is False

    async def test_touch_refreshes_interest(self, registry: JobRegistry):
        await _seed(registry, "j1")
        _idle_for(registry, "j1", 200)
        registry.touch("j1")
        assert registry.is_abandoned("j1", 90) is False

    async def test_evict_drops_the_interest_entry(self, registry: JobRegistry):
        await _seed(registry, "j1")
        registry.evict("j1")
        assert "j1" not in registry._last_interest


class TestAbandon:
    async def test_marks_the_job_failed(self, registry: JobRegistry):
        await _seed(registry, "j1")
        await registry.abandon("j1")

        status = registry.get("j1")
        assert status.state == JobState.failed
        assert status.error.code == "abandoned"
        assert status.finished_at is not None

    async def test_unknown_job_raises(self, registry: JobRegistry):
        """The claim route suppresses this; it must not be silent here."""
        with pytest.raises(KeyError):
            await registry.abandon("never-seen")


class TestClaimSkipsAbandoned:
    """The whole point: a worker is never handed a job nobody wants."""

    def _submit(self, api_client: TestClient, n: int) -> str:
        r = api_client.post("/chapters", json={"url": _URL.format(n)})
        assert r.status_code == 202
        return r.json()["job_id"]

    def test_abandoned_job_is_skipped_for_the_next_one(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        stale = self._submit(api_client, 1)
        wanted = self._submit(api_client, 2)
        _idle_for(api_client.app.state.registry, stale, 200)

        r = api_client.get("/internal/jobs/next?wait=1", headers=worker_auth)

        assert r.status_code == 200
        assert r.json()["job_id"] == wanted

    def test_skipped_job_is_failed_as_abandoned(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        stale = self._submit(api_client, 1)
        self._submit(api_client, 2)
        _idle_for(api_client.app.state.registry, stale, 200)

        api_client.get("/internal/jobs/next?wait=1", headers=worker_auth)

        status = api_client.get(f"/jobs/{stale}").json()
        assert status["state"] == "failed"
        assert status["error"]["code"] == "abandoned"

    def test_all_abandoned_returns_204_without_hanging(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        """A run of skips shares one deadline, so the hold stays bounded."""
        for n in (1, 2, 3):
            job_id = self._submit(api_client, n)
            _idle_for(api_client.app.state.registry, job_id, 200)

        started = time.monotonic()
        r = api_client.get("/internal/jobs/next?wait=0.2", headers=worker_auth)

        assert r.status_code == 204
        assert time.monotonic() - started < 2.0

    def test_manifest_poll_keeps_a_job_claimable(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        """The reader's own polling is what speaks for a job it has open."""
        job_id = self._submit(api_client, 1)
        _idle_for(api_client.app.state.registry, job_id, 200)

        # 409: queued, nothing published yet. Still a live client asking.
        assert api_client.get(f"/chapters/{job_id}/manifest").status_code == 409

        r = api_client.get("/internal/jobs/next?wait=1", headers=worker_auth)
        assert r.json()["job_id"] == job_id

    def test_turning_a_page_keeps_a_job_claimable(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        """Reading is presence, and it happens all through detection.

        Every page image is uploaded before the *first* manifest is
        published, so pages are fetchable from the moment the chapter
        opens — not only once it is `ready`. A reader turning pages
        through a half-panelled chapter is the normal case, and it must
        not depend on the poll timer alone to stay alive.
        """
        from svr_api.jobs import keys

        job_id = self._submit(api_client, 1)
        registry = api_client.app.state.registry
        registry.storage.put_bytes(
            keys.page_key(job_id, "001.webp"), b"webp", "image/webp"
        )
        _idle_for(registry, job_id, 200)

        assert api_client.get(f"/chapters/{job_id}/pages/001.webp").status_code == 200

        r = api_client.get("/internal/jobs/next?wait=1", headers=worker_auth)
        assert r.json()["job_id"] == job_id

    def test_status_poll_keeps_a_job_claimable(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        """read.tsx hits GET /jobs/{id} on mount, via recordChapterView."""
        job_id = self._submit(api_client, 1)
        _idle_for(api_client.app.state.registry, job_id, 200)

        api_client.get(f"/jobs/{job_id}")

        r = api_client.get("/internal/jobs/next?wait=1", headers=worker_auth)
        assert r.json()["job_id"] == job_id

    def test_a_live_subscriber_keeps_a_job_claimable(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        """The claim route consults presence, not only the clock.

        A submitter parked on the status card holds one SSE connection
        open and touches nothing else, so a deep queue can leave them
        arbitrarily idle by the timestamp while they are plainly still
        there.

        Subscribed through the app's own portal rather than an HTTP
        stream: TestClient blocks on an open response body until it
        closes, so it cannot hold one and issue the claim. That is the
        same limitation that keeps the disconnect half of this in the
        registry tests, and why both halves were also driven against a
        real server with curl.
        """
        job_id = self._submit(api_client, 1)
        registry = api_client.app.state.registry
        stream = registry.subscribe(job_id)
        api_client.portal.call(stream.__anext__)  # registers the subscriber
        _idle_for(registry, job_id, 5000)

        try:
            r = api_client.get("/internal/jobs/next?wait=1", headers=worker_auth)
            assert r.status_code == 200
            assert r.json()["job_id"] == job_id
        finally:
            api_client.portal.call(stream.aclose)

    def test_the_job_is_skipped_once_that_subscriber_leaves(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        """The other side of the same coin, through the same route.

        Together these two are the whole mechanism: presence wins while
        the stream is open, and the clock takes over the moment it is not.
        """
        job_id = self._submit(api_client, 1)
        registry = api_client.app.state.registry
        stream = registry.subscribe(job_id)
        api_client.portal.call(stream.__anext__)
        api_client.portal.call(stream.aclose)
        # Closing restarts the clock rather than stopping it, so the wait
        # has to happen after the close, not before.
        _idle_for(registry, job_id, 200)

        r = api_client.get("/internal/jobs/next?wait=0.2", headers=worker_auth)

        assert r.status_code == 204
        assert api_client.get(f"/jobs/{job_id}").json()["error"]["code"] == "abandoned"

    def test_claim_wait_is_capped(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        """A worker must not be able to pin the connection open."""
        api_client.app.state.settings.claim_wait_max_seconds = 0.05

        started = time.monotonic()
        r = api_client.get("/internal/jobs/next?wait=600", headers=worker_auth)

        assert r.status_code == 204
        assert time.monotonic() - started < 2.0


class TestPreemptInFlight:
    """The status push is the only channel back to a *running* job.

    Workers have no ingress, so a job already claimed cannot be cancelled
    by reaching out to it. The answer to its next progress report is
    where it learns to stop.
    """

    def _claimed(self, api_client: TestClient, worker_auth: dict[str, str]) -> str:
        r = api_client.post("/chapters", json={"url": _URL.format(1)})
        job_id = r.json()["job_id"]
        api_client.get("/internal/jobs/next?wait=1", headers=worker_auth)
        api_client.post(
            f"/internal/jobs/{job_id}/status",
            headers=worker_auth,
            json={"state": "detecting", "message": "Detecting page 1 of 40…"},
        )
        return job_id

    def test_push_from_a_dropped_job_answers_abandoned(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        job_id = self._claimed(api_client, worker_auth)
        _idle_for(api_client.app.state.registry, job_id, 200)

        r = api_client.post(
            f"/internal/jobs/{job_id}/status",
            headers=worker_auth,
            json={"message": "Panelled 5 of 40 pages — batch 1 of 8."},
        )

        assert r.status_code == 200
        assert r.json()["status"]["state"] == "failed"
        assert r.json()["status"]["error"]["code"] == "abandoned"

    def test_push_from_a_watched_job_applies_normally(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        """Worker activity is not client interest, but it must not be punished."""
        job_id = self._claimed(api_client, worker_auth)
        api_client.get(f"/jobs/{job_id}")  # a client is still asking

        r = api_client.post(
            f"/internal/jobs/{job_id}/status",
            headers=worker_auth,
            json={"message": "Panelled 5 of 40 pages — batch 1 of 8."},
        )

        assert r.json()["status"]["state"] == "detecting"
        assert r.json()["status"]["message"].startswith("Panelled 5")

    def test_worker_heartbeats_cannot_mutate_a_dropped_job(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        """The worker keeps going until its next boundary. That is fine."""
        job_id = self._claimed(api_client, worker_auth)
        _idle_for(api_client.app.state.registry, job_id, 200)
        api_client.post(
            f"/internal/jobs/{job_id}/status",
            headers=worker_auth,
            json={"message": "first"},
        )

        r = api_client.post(
            f"/internal/jobs/{job_id}/status",
            headers=worker_auth,
            json={"state": "detecting", "message": "still going"},
        )

        assert r.json()["status"]["state"] == "failed"
        assert r.json()["status"]["message"] != "still going"

    def test_a_late_ready_push_cannot_resurrect_a_dropped_job(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        """Otherwise a preempted chapter comes back `ready` with holes in it."""
        job_id = self._claimed(api_client, worker_auth)
        _idle_for(api_client.app.state.registry, job_id, 200)
        api_client.post(
            f"/internal/jobs/{job_id}/status", headers=worker_auth, json={"message": "x"}
        )

        r = api_client.post(
            f"/internal/jobs/{job_id}/status",
            headers=worker_auth,
            json={"state": "ready", "message": "Ready!"},
        )

        assert r.json()["status"]["state"] == "failed"
        assert api_client.get(f"/jobs/{job_id}").json()["state"] == "failed"

    def test_a_reaped_job_can_still_finish(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        """The dropped-job guard is scoped to `abandoned`, not to failure.

        A job the reaper gave up on whose worker turns out to be alive
        should still be allowed to report ready.
        """
        job_id = self._claimed(api_client, worker_auth)
        registry = api_client.app.state.registry
        _age_updated_at(registry, job_id, 400)
        assert await_sync(api_client, registry, 180) == [job_id]

        r = api_client.post(
            f"/internal/jobs/{job_id}/status",
            headers=worker_auth,
            json={"state": "ready", "message": "Ready!"},
        )

        assert r.json()["status"]["state"] == "ready"


def _age_updated_at(registry: JobRegistry, job_id: str, seconds: float) -> None:
    """Backdate worker silence, the way test_reaper.py does."""
    status = registry.get(job_id)
    registry._jobs[job_id] = status.model_copy(
        update={
            "updated_at": datetime.now(timezone.utc) - timedelta(seconds=seconds)
        }
    )


def await_sync(api_client: TestClient, registry: JobRegistry, threshold: float):
    """Run the reaper from the TestClient's portal, not a fresh loop.

    ``registry.update`` takes a per-job ``asyncio.Lock``, and those are
    loop-affiliated — driving them from ``asyncio.run`` here would bind
    the lock to a loop the app never uses again.
    """
    return api_client.portal.call(registry.reap_stale, threshold, set())


class TestResubmitAfterAbandon:
    def test_abandoned_chapter_rebuilds_instead_of_replaying(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        """Otherwise the reader who comes back is stuck on a dead cache hit.

        The error card offers no retry, so a cached `abandoned` would make
        the chapter permanently unopenable — strictly worse than the
        wasted CPU this whole change exists to save.
        """
        url = _URL.format(1)
        first = api_client.post("/chapters", json={"url": url}).json()["job_id"]
        _idle_for(api_client.app.state.registry, first, 200)
        api_client.get("/internal/jobs/next?wait=0.2", headers=worker_auth)
        assert api_client.get(f"/jobs/{first}").json()["error"]["code"] == "abandoned"

        again = api_client.post("/chapters", json={"url": url})

        assert again.status_code == 202
        assert again.json()["state"] == "queued"
