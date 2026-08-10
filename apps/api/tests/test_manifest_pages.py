"""Tests for GET /chapters/{id}/manifest and /pages/{filename}."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from svr_api.jobs.registry import JobRegistry
from svr_api.schemas import JobState

_URL = "https://mangakatana.com/manga/boku-no-hero-academia.551/c1"


@pytest.fixture
def client(api_client: TestClient) -> TestClient:
    async def _noop(**_kwargs) -> None:
        return None

    api_client.app.state.run_pipeline = _noop
    return api_client


def _create_job(client: TestClient) -> str:
    return client.post("/chapters", json={"url": _URL}).json()["job_id"]


def _make_ready(client: TestClient, job_id: str, tmp: Path) -> Path:
    """Drop a fake manifest + one page image on disk and mark the job ready."""
    registry: JobRegistry = client.app.state.registry
    job_dir = registry.job_dir(job_id)
    (job_dir / "pages").mkdir()
    (job_dir / "pages" / "001.webp").write_bytes(b"fake-webp-bytes")
    (job_dir / "manifest.json").write_text(
        json.dumps(
            {
                "chapter": "1",
                "pages_base": "pages",  # relative on disk
                "pages": [
                    {
                        "image": "001.webp",
                        "width": 800,
                        "height": 1200,
                        "panels": [],
                    }
                ],
            }
        )
    )
    asyncio.run(registry.update(job_id, state=JobState.ready, message="Ready!"))
    return job_dir


class TestManifest:
    def test_404_unknown_job(self, client: TestClient):
        r = client.get("/chapters/nope/manifest")
        assert r.status_code == 404

    def test_409_when_not_ready(self, client: TestClient):
        job_id = _create_job(client)
        r = client.get(f"/chapters/{job_id}/manifest")
        assert r.status_code == 409
        assert r.json()["status"]["state"] == "queued"

    def test_returns_manifest_with_absolute_pages_base(
        self, client: TestClient, tmp_path: Path
    ):
        job_id = _create_job(client)
        _make_ready(client, job_id, tmp_path)
        r = client.get(f"/chapters/{job_id}/manifest")
        assert r.status_code == 200
        m = r.json()
        assert m["pages_base"] == f"/chapters/{job_id}/pages"
        assert m["pages"][0]["image"] == "001.webp"


class TestPageImage:
    def test_404_unknown_job(self, client: TestClient):
        r = client.get("/chapters/nope/pages/001.webp")
        assert r.status_code == 404

    def test_404_missing_file(self, client: TestClient, tmp_path: Path):
        job_id = _create_job(client)
        _make_ready(client, job_id, tmp_path)
        r = client.get(f"/chapters/{job_id}/pages/002.webp")
        assert r.status_code == 404

    def test_serves_page_bytes_with_cache_header(
        self, client: TestClient, tmp_path: Path
    ):
        job_id = _create_job(client)
        _make_ready(client, job_id, tmp_path)
        r = client.get(f"/chapters/{job_id}/pages/001.webp")
        assert r.status_code == 200
        assert r.content == b"fake-webp-bytes"
        assert "immutable" in r.headers["cache-control"]

    def test_rejects_path_traversal(self, client: TestClient, tmp_path: Path):
        job_id = _create_job(client)
        _make_ready(client, job_id, tmp_path)
        r = client.get(f"/chapters/{job_id}/pages/..%2Fmanifest.json")
        # 400 (our validator) or 404 (starlette normalizes) — never 200.
        assert r.status_code in (400, 404)
        assert r.headers.get("content-type", "").startswith(
            ("application/json", "text/plain")
        )

    def test_rejects_disallowed_extension(self, client: TestClient, tmp_path: Path):
        job_id = _create_job(client)
        _make_ready(client, job_id, tmp_path)
        r = client.get(f"/chapters/{job_id}/pages/status.json")
        assert r.status_code == 400
