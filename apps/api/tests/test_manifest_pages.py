"""Tests for GET /chapters/{id}/manifest and /pages/{filename}."""

from __future__ import annotations

import asyncio
import json

import pytest
from fastapi.testclient import TestClient
from svr_api.jobs import keys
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


def _make_ready(client: TestClient, job_id: str) -> None:
    """Seed a fake manifest + one page image in storage, mark the job ready.

    Writes through the storage seam rather than to raw paths, so these
    stay honest against whichever backend is configured.
    """
    registry: JobRegistry = client.app.state.registry
    storage = registry.storage
    storage.put_bytes(keys.page_key(job_id, "001.webp"), b"fake-webp-bytes", "image/webp")
    storage.put_bytes(
        keys.manifest_key(job_id),
        json.dumps(
            {
                "chapter": "1",
                "pages_base": "pages",  # relative as stored
                "pages": [
                    {
                        "image": "001.webp",
                        "width": 800,
                        "height": 1200,
                        "panels": [],
                        "boxes": [],
                    }
                ],
            }
        ).encode(),
        "application/json",
    )
    asyncio.run(registry.update(job_id, state=JobState.ready, message="Ready!"))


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
        self, client: TestClient
    ):
        job_id = _create_job(client)
        _make_ready(client, job_id)
        r = client.get(f"/chapters/{job_id}/manifest")
        assert r.status_code == 200
        m = r.json()
        assert m["pages_base"] == f"/chapters/{job_id}/pages"
        assert m["pages"][0]["image"] == "001.webp"


class TestPageImage:
    def test_404_unknown_job(self, client: TestClient):
        r = client.get("/chapters/nope/pages/001.webp")
        assert r.status_code == 404

    def test_404_missing_file(self, client: TestClient):
        job_id = _create_job(client)
        _make_ready(client, job_id)
        r = client.get(f"/chapters/{job_id}/pages/002.webp")
        assert r.status_code == 404

    def test_serves_page_bytes_with_cache_header(
        self, client: TestClient
    ):
        job_id = _create_job(client)
        _make_ready(client, job_id)
        r = client.get(f"/chapters/{job_id}/pages/001.webp")
        assert r.status_code == 200
        assert r.content == b"fake-webp-bytes"
        assert "immutable" in r.headers["cache-control"]

    def test_redirects_when_the_backend_can_presign(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ):
        """The branch that actually ships.

        Against Spaces the API hands back a signed URL instead of bytes,
        so the bucket stays private and no page data flows through the
        API. The local backend returns None from presigned_url and never
        takes this path, so it has to be forced here.
        """
        job_id = _create_job(client)
        _make_ready(client, job_id)

        registry: JobRegistry = client.app.state.registry
        signed = "https://smart-vanga-reader.ams3.digitaloceanspaces.com/x?sig=abc"
        monkeypatch.setattr(
            registry.storage, "presigned_url", lambda key, ttl: signed
        )

        r = client.get(f"/chapters/{job_id}/pages/001.webp", follow_redirects=False)
        assert r.status_code == 307
        assert r.headers["location"] == signed

    def test_presign_is_scoped_to_the_requested_job(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ):
        """The signed key must be built from the job in the path.

        A signed URL is a bearer token for one object — signing the wrong
        key would hand a reader access to another job's pages.
        """
        job_id = _create_job(client)
        _make_ready(client, job_id)

        registry: JobRegistry = client.app.state.registry
        seen: list[str] = []

        def _capture(key: str, ttl: int) -> str:
            seen.append(key)
            return "https://example.invalid/signed"

        monkeypatch.setattr(registry.storage, "presigned_url", _capture)
        client.get(f"/chapters/{job_id}/pages/001.webp", follow_redirects=False)

        assert seen == [keys.page_key(job_id, "001.webp")]

    def test_rejects_path_traversal(self, client: TestClient):
        job_id = _create_job(client)
        _make_ready(client, job_id)
        r = client.get(f"/chapters/{job_id}/pages/..%2Fmanifest.json")
        # 400 (our validator) or 404 (starlette normalizes) — never 200.
        assert r.status_code in (400, 404)
        assert r.headers.get("content-type", "").startswith(
            ("application/json", "text/plain")
        )

    def test_rejects_disallowed_extension(self, client: TestClient):
        job_id = _create_job(client)
        _make_ready(client, job_id)
        r = client.get(f"/chapters/{job_id}/pages/status.json")
        assert r.status_code == 400
