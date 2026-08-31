"""Tests for GET /jobs/{id}.

Submission itself lives in ``test_ingestion.py`` — it is a two-call
protocol now and needs the room. Jobs here are enqueued directly, the
way the rest of the suite drives the registry.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from .conftest import enqueue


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
