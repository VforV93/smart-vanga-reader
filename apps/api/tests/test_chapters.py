"""Integration tests for POST /chapters and GET /jobs/{id}.

The real pipeline is replaced with a no-op runner so we can exercise
the endpoint + registry + cache semantics without touching the network
or PyTorch.
"""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from svr_api.jobs.ids import job_id_for, normalize_url
from svr_api.jobs.registry import JobRegistry
from svr_api.schemas import JobError, JobState

_REFERENCE_URL = "https://mangakatana.com/manga/boku-no-hero-academia.551/c1"


@pytest.fixture
def client_with_noop_runner(api_client: TestClient) -> TestClient:
    """API client whose background pipeline runner does nothing (leaves
    the job stuck in ``queued``). Tests that want a specific terminal
    state drive the registry directly after the POST."""

    async def _noop(**_kwargs) -> None:
        return None

    api_client.app.state.run_pipeline = _noop
    return api_client


class TestPostChapters:
    def test_valid_url_creates_job_returns_202(
        self, client_with_noop_runner: TestClient
    ):
        r = client_with_noop_runner.post("/chapters", json={"url": _REFERENCE_URL})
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
        assert body["model"]["name"] == "magi_v2"
        assert body["pipeline_version"]

    def test_second_post_same_url_returns_200_same_id(
        self, client_with_noop_runner: TestClient
    ):
        r1 = client_with_noop_runner.post("/chapters", json={"url": _REFERENCE_URL})
        r2 = client_with_noop_runner.post("/chapters", json={"url": _REFERENCE_URL})
        assert r1.status_code == 202
        assert r2.status_code == 200
        assert r1.json()["job_id"] == r2.json()["job_id"]

    def test_normalization_dedupes_across_variants(
        self, client_with_noop_runner: TestClient
    ):
        # Query strings and trailing slashes should not create new jobs.
        r1 = client_with_noop_runner.post(
            "/chapters", json={"url": _REFERENCE_URL + "/"}
        )
        r2 = client_with_noop_runner.post(
            "/chapters", json={"url": _REFERENCE_URL + "?utm=nope"}
        )
        assert r1.json()["job_id"] == r2.json()["job_id"]

    def test_invalid_host_returns_400_invalid_url(
        self, client_with_noop_runner: TestClient
    ):
        r = client_with_noop_runner.post(
            "/chapters", json={"url": "https://example.com/manga/x.1/c1"}
        )
        assert r.status_code == 400
        assert r.json()["detail"]["code"] == "invalid_url"

    def test_invalid_path_returns_400_invalid_url(
        self, client_with_noop_runner: TestClient
    ):
        r = client_with_noop_runner.post(
            "/chapters", json={"url": "https://mangakatana.com/random/page"}
        )
        assert r.status_code == 400
        assert r.json()["detail"]["code"] == "invalid_url"

    def test_malformed_url_400_from_pydantic(
        self, client_with_noop_runner: TestClient
    ):
        r = client_with_noop_runner.post("/chapters", json={"url": "not a url"})
        assert r.status_code in (400, 422)  # pydantic HttpUrl gives 422

    def test_cache_hit_on_failed_returns_existing_status(
        self, client_with_noop_runner: TestClient
    ):
        r1 = client_with_noop_runner.post("/chapters", json={"url": _REFERENCE_URL})
        job_id = r1.json()["job_id"]

        # Simulate the pipeline having failed.
        registry: JobRegistry = client_with_noop_runner.app.state.registry
        asyncio.get_event_loop().run_until_complete(
            registry.update(
                job_id,
                state=JobState.failed,
                message="boom",
                error=JobError(code="download_failed", message="boom"),
            )
        )

        r2 = client_with_noop_runner.post("/chapters", json={"url": _REFERENCE_URL})
        assert r2.status_code == 200
        assert r2.json()["state"] == "failed"
        assert r2.json()["error"]["code"] == "download_failed"


class TestGetJob:
    def test_returns_job(self, client_with_noop_runner: TestClient):
        posted = client_with_noop_runner.post(
            "/chapters", json={"url": _REFERENCE_URL}
        ).json()
        r = client_with_noop_runner.get(f"/jobs/{posted['job_id']}")
        assert r.status_code == 200
        assert r.json()["job_id"] == posted["job_id"]

    def test_unknown_id_404(self, client_with_noop_runner: TestClient):
        r = client_with_noop_runner.get("/jobs/no-such-id")
        assert r.status_code == 404
