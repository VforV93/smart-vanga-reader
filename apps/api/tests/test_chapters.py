"""Integration tests for POST /chapters and GET /jobs/{id}.

No worker is attached, so a submitted job is enqueued and stays
``queued`` — which is exactly what we want for exercising the endpoint,
registry, and cache semantics without touching the network or PyTorch.
"""

from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient
from svr_api.jobs.ids import job_id_for, normalize_url
from svr_api.jobs.registry import JobRegistry
from svr_api.schemas import JobError, JobState

_REFERENCE_URL = "https://mangakatana.com/manga/boku-no-hero-academia.551/c1"


class TestPostChapters:
    def test_valid_url_creates_job_returns_202(
        self, api_client: TestClient
    ):
        r = api_client.post("/chapters", json={"url": _REFERENCE_URL})
        assert r.status_code == 202
        body = r.json()
        expected_id = job_id_for(
            normalize_url(_REFERENCE_URL, {"mangakatana.com", "www.mangakatana.com"})
        )
        assert body["job_id"] == expected_id
        assert body["state"] == "queued"
        assert body["message"] == "Starting…"
        assert body["source_url"].startswith("https://mangakatana.com/")
        assert body["created_at"]
        # Unset until a worker claims it — the API loads no detector.
        assert body["model"] is None
        assert body["pipeline_version"]

    def test_second_post_same_url_returns_200_same_id(
        self, api_client: TestClient
    ):
        r1 = api_client.post("/chapters", json={"url": _REFERENCE_URL})
        r2 = api_client.post("/chapters", json={"url": _REFERENCE_URL})
        assert r1.status_code == 202
        assert r2.status_code == 200
        assert r1.json()["job_id"] == r2.json()["job_id"]

    def test_normalization_dedupes_across_variants(
        self, api_client: TestClient
    ):
        # Query strings and trailing slashes should not create new jobs.
        r1 = api_client.post(
            "/chapters", json={"url": _REFERENCE_URL + "/"}
        )
        r2 = api_client.post(
            "/chapters", json={"url": _REFERENCE_URL + "?utm=nope"}
        )
        assert r1.json()["job_id"] == r2.json()["job_id"]

    def test_invalid_host_returns_400_invalid_url(
        self, api_client: TestClient
    ):
        r = api_client.post(
            "/chapters", json={"url": "https://example.com/manga/x.1/c1"}
        )
        assert r.status_code == 400
        assert r.json()["detail"]["code"] == "invalid_url"

    def test_invalid_path_returns_400_invalid_url(
        self, api_client: TestClient
    ):
        r = api_client.post(
            "/chapters", json={"url": "https://mangakatana.com/random/page"}
        )
        assert r.status_code == 400
        assert r.json()["detail"]["code"] == "invalid_url"

    def test_malformed_url_400_from_pydantic(
        self, api_client: TestClient
    ):
        r = api_client.post("/chapters", json={"url": "not a url"})
        assert r.status_code in (400, 422)  # pydantic HttpUrl gives 422

    def test_cache_hit_on_failed_returns_existing_status(
        self, api_client: TestClient
    ):
        r1 = api_client.post("/chapters", json={"url": _REFERENCE_URL})
        job_id = r1.json()["job_id"]

        # Simulate the pipeline having failed.
        registry: JobRegistry = api_client.app.state.registry
        # asyncio.run, not get_event_loop().run_until_complete(): the
        # latter is deprecated and only worked while no earlier test had
        # closed a loop, which made this quietly order-dependent.
        asyncio.run(
            registry.update(
                job_id,
                state=JobState.failed,
                message="boom",
                error=JobError(code="download_failed", message="boom"),
            )
        )

        r2 = api_client.post("/chapters", json={"url": _REFERENCE_URL})
        assert r2.status_code == 200
        assert r2.json()["state"] == "failed"
        assert r2.json()["error"]["code"] == "download_failed"


class TestGetJob:
    def test_returns_job(self, api_client: TestClient):
        posted = api_client.post(
            "/chapters", json={"url": _REFERENCE_URL}
        ).json()
        r = api_client.get(f"/jobs/{posted['job_id']}")
        assert r.status_code == 200
        assert r.json()["job_id"] == posted["job_id"]

    def test_unknown_id_404(self, api_client: TestClient):
        r = api_client.get("/jobs/no-such-id")
        assert r.status_code == 404
