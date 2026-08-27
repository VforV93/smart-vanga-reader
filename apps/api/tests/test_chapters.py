"""Integration tests for POST /chapters and GET /jobs/{id}.

Ingestion is disabled during the pivot to user-supplied content, so the
submission tests pin the gap contract: every well-formed submission gets
the same typed 503, and nothing is created by the attempt. GET /jobs is
exercised against jobs enqueued directly, the way the rest of the suite
drives the registry.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from .conftest import enqueue

_REFERENCE_URL = "https://example.com/some/chapter"


class TestPostChaptersDisabled:
    def test_valid_body_returns_503_ingestion_disabled(
        self, api_client: TestClient
    ):
        r = api_client.post("/chapters", json={"url": _REFERENCE_URL})
        assert r.status_code == 503
        assert r.json()["detail"]["code"] == "ingestion_disabled"

    def test_rejection_leaves_nothing_behind(self, api_client: TestClient):
        api_client.post("/chapters", json={"url": _REFERENCE_URL})
        assert api_client.app.state.registry._jobs == {}
        assert api_client.app.state.queue.depth() == 0

    def test_malformed_body_still_422_from_pydantic(
        self, api_client: TestClient
    ):
        # The wire shape survives the gap so the client's error handling
        # does too: a malformed body is a validation error, not a 503.
        r = api_client.post("/chapters", json={"url": "not a url"})
        assert r.status_code == 422


class TestGetJob:
    def test_returns_job(self, api_client: TestClient):
        job_id = enqueue(api_client, 1)
        r = api_client.get(f"/jobs/{job_id}")
        assert r.status_code == 200
        body = r.json()
        assert body["job_id"] == job_id
        assert body["state"] == "queued"

    def test_unknown_id_404(self, api_client: TestClient):
        r = api_client.get("/jobs/no-such-id")
        assert r.status_code == 404
