"""Tests for the worker-facing /internal endpoints and the job queue."""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient
from svr_api.jobs.queue import InMemoryQueue
from svr_api.schemas import QueuedJob

_URL = "https://mangakatana.com/manga/boku-no-hero-academia.551/c1"


def _submit(api_client: TestClient) -> str:
    return api_client.post("/chapters", json={"url": _URL}).json()["job_id"]


class TestAuth:
    """An open queue endpoint would let anyone drain jobs or forge progress."""

    def test_claim_without_token_is_401(self, api_client: TestClient):
        r = api_client.get("/internal/jobs/next?wait=0.01")
        assert r.status_code == 401

    def test_claim_with_wrong_token_is_401(self, api_client: TestClient):
        r = api_client.get(
            "/internal/jobs/next?wait=0.01",
            headers={"Authorization": "Bearer nope"},
        )
        assert r.status_code == 401

    def test_status_push_without_token_is_401(self, api_client: TestClient):
        job_id = _submit(api_client)
        r = api_client.post(
            f"/internal/jobs/{job_id}/status", json={"message": "pwned"}
        )
        assert r.status_code == 401

    def test_rejected_push_does_not_mutate_the_job(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        job_id = _submit(api_client)
        api_client.post(f"/internal/jobs/{job_id}/status", json={"message": "pwned"})
        assert api_client.get(f"/jobs/{job_id}").json()["message"] == "Starting…"


class TestClaim:
    def test_submitted_job_is_claimable(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        job_id = _submit(api_client)
        r = api_client.get("/internal/jobs/next?wait=1", headers=worker_auth)
        assert r.status_code == 200
        assert r.json()["job_id"] == job_id
        # A fresh submission, not a continuation — the worker fetches the
        # chapter from the source rather than rebuilding it from storage.
        assert r.json()["resume"] is False

    def test_empty_queue_returns_204(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        r = api_client.get("/internal/jobs/next?wait=0.05", headers=worker_auth)
        assert r.status_code == 204

    def test_a_job_is_handed_out_only_once(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        """Two workers must not both process the same chapter."""
        _submit(api_client)
        first = api_client.get("/internal/jobs/next?wait=1", headers=worker_auth)
        second = api_client.get("/internal/jobs/next?wait=0.05", headers=worker_auth)
        assert first.status_code == 200
        assert second.status_code == 204

    def test_cache_hit_does_not_requeue(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        """Re-posting a known URL is a cache hit, not a second unit of work."""
        _submit(api_client)
        api_client.post("/chapters", json={"url": _URL})  # 200 cache hit
        assert (
            api_client.get("/internal/jobs/next?wait=1", headers=worker_auth).status_code
            == 200
        )
        assert (
            api_client.get(
                "/internal/jobs/next?wait=0.05", headers=worker_auth
            ).status_code
            == 204
        )


class TestPushStatus:
    def test_applies_state_and_message(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        job_id = _submit(api_client)
        r = api_client.post(
            f"/internal/jobs/{job_id}/status",
            headers=worker_auth,
            json={"state": "downloading", "message": "Downloading page 1 of 24…"},
        )
        assert r.status_code == 200
        assert r.json()["status"]["state"] == "downloading"
        assert api_client.get(f"/jobs/{job_id}").json()["state"] == "downloading"

    def test_omitted_fields_are_left_alone(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        """A progress tick must not wipe the state the worker set earlier."""
        job_id = _submit(api_client)
        api_client.post(
            f"/internal/jobs/{job_id}/status",
            headers=worker_auth,
            json={"state": "downloading", "message": "start"},
        )
        r = api_client.post(
            f"/internal/jobs/{job_id}/status",
            headers=worker_auth,
            json={"progress": {"current": 3, "total": 24}},
        )
        assert r.json()["status"]["state"] == "downloading"
        assert r.json()["status"]["progress"] == {"current": 3, "total": 24}

    def test_explicit_null_clears_the_field(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        """Distinct from omission — this is how a phase ends."""
        job_id = _submit(api_client)
        api_client.post(
            f"/internal/jobs/{job_id}/status",
            headers=worker_auth,
            json={"progress": {"current": 3, "total": 24}},
        )
        r = api_client.post(
            f"/internal/jobs/{job_id}/status",
            headers=worker_auth,
            json={"progress": None},
        )
        assert r.json()["status"]["progress"] is None

    def test_worker_reports_the_model(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        """The API creates jobs with model unset; the worker fills it in."""
        job_id = _submit(api_client)
        assert api_client.get(f"/jobs/{job_id}").json()["model"] is None

        r = api_client.post(
            f"/internal/jobs/{job_id}/status",
            headers=worker_auth,
            json={
                "model": {
                    "name": "magi_v2_ultra",
                    "revision": "step-12000",
                    "device": "cpu",
                }
            },
        )
        assert r.json()["status"]["model"]["name"] == "magi_v2_ultra"
        assert r.json()["status"]["model"]["revision"] == "step-12000"

    def test_terminal_push_sets_finished_at(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        job_id = _submit(api_client)
        r = api_client.post(
            f"/internal/jobs/{job_id}/status",
            headers=worker_auth,
            json={"state": "ready", "message": "Ready!"},
        )
        assert r.json()["status"]["finished_at"] is not None

    def test_unknown_job_404(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        r = api_client.post(
            "/internal/jobs/no-such-job/status",
            headers=worker_auth,
            json={"message": "hi"},
        )
        assert r.status_code == 404

    def test_worker_cannot_forge_immutable_fields(
        self, api_client: TestClient, worker_auth: dict[str, str]
    ):
        """JobStatusUpdate is the worker's whole write surface.

        Fields the API owns — identity, creation time — are not on that
        model, so they are dropped rather than applied.
        """
        job_id = _submit(api_client)
        created_at = api_client.get(f"/jobs/{job_id}").json()["created_at"]

        r = api_client.post(
            f"/internal/jobs/{job_id}/status",
            headers=worker_auth,
            json={
                "message": "ok",
                "job_id": "hijacked",
                "created_at": "2000-01-01T00:00:00Z",
                "pipeline_version": "9.9.9",
            },
        )
        assert r.status_code == 200
        assert r.json()["status"]["job_id"] == job_id
        assert r.json()["status"]["created_at"] == created_at
        assert r.json()["status"]["pipeline_version"] != "9.9.9"


class TestInMemoryQueue:
    async def test_put_then_claim_returns_the_job(self):
        q = InMemoryQueue()
        await q.put(QueuedJob(job_id="a", source_url="https://x/1"))
        claimed = await q.claim(timeout=1)
        assert claimed is not None and claimed.job_id == "a"

    async def test_claim_times_out_to_none(self):
        assert await InMemoryQueue().claim(timeout=0.05) is None

    async def test_fifo_order(self):
        q = InMemoryQueue()
        for i in "abc":
            await q.put(QueuedJob(job_id=i, source_url="https://x/1"))
        assert [(await q.claim(1)).job_id for _ in "abc"] == ["a", "b", "c"]

    async def test_waiting_claim_wakes_on_put(self):
        """The long-poll must return promptly, not after its full timeout."""
        q = InMemoryQueue()

        async def put_soon() -> None:
            await asyncio.sleep(0.05)
            await q.put(QueuedJob(job_id="late", source_url="https://x/1"))

        asyncio.create_task(put_soon())
        claimed = await asyncio.wait_for(q.claim(timeout=5), timeout=2)
        assert claimed is not None and claimed.job_id == "late"

    async def test_timeout_leaves_the_queue_usable(self):
        q = InMemoryQueue()
        assert await q.claim(timeout=0.05) is None
        await q.put(QueuedJob(job_id="after", source_url="https://x/1"))
        assert (await q.claim(timeout=1)).job_id == "after"

    async def test_depth_tracks_pending_jobs(self):
        q = InMemoryQueue()
        assert q.depth() == 0
        await q.put(QueuedJob(job_id="a", source_url="https://x/1"))
        assert q.depth() == 1
        await q.claim(timeout=1)
        assert q.depth() == 0


@pytest.mark.parametrize("wait", [0.01, 0.05])
async def test_concurrent_claims_never_double_hand_out(wait: float):
    """Ten workers racing on one job: exactly one wins."""
    q = InMemoryQueue()
    await q.put(QueuedJob(job_id="only", source_url="https://x/1"))
    results = await asyncio.gather(*(q.claim(timeout=wait) for _ in range(10)))
    assert [r for r in results if r is not None].__len__() == 1
