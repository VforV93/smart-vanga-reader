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


def _create_job(api_client: TestClient) -> str:
    return api_client.post("/chapters", json={"url": _URL}).json()["job_id"]


def _make_ready(api_client: TestClient, job_id: str) -> None:
    """Seed a fake manifest + one page image in storage, mark the job ready.

    Writes through the storage seam rather than to raw paths, so these
    stay honest against whichever backend is configured.
    """
    registry: JobRegistry = api_client.app.state.registry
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
    def test_404_unknown_job(self, api_client: TestClient):
        r = api_client.get("/chapters/nope/manifest")
        assert r.status_code == 404

    def test_409_when_not_ready(self, api_client: TestClient):
        job_id = _create_job(api_client)
        r = api_client.get(f"/chapters/{job_id}/manifest")
        assert r.status_code == 409
        assert r.json()["status"]["state"] == "queued"

    def test_returns_manifest_with_absolute_pages_base(
        self, api_client: TestClient
    ):
        job_id = _create_job(api_client)
        _make_ready(api_client, job_id)
        r = api_client.get(f"/chapters/{job_id}/manifest")
        assert r.status_code == 200
        m = r.json()
        assert m["pages_base"] == f"/chapters/{job_id}/pages"
        assert m["pages"][0]["image"] == "001.webp"


class TestPartialManifest:
    """A detecting job serves whatever batches have landed.

    This is what lets the reader open a chapter mid-detection instead of
    waiting for the last page — the gate is "a manifest exists", not
    "the job is ready".
    """

    def test_served_while_still_detecting(self, api_client: TestClient):
        job_id = _create_job(api_client)
        _seed_partial(api_client, job_id)

        r = api_client.get(f"/chapters/{job_id}/manifest")
        assert r.status_code == 200
        m = r.json()
        assert m["complete"] is False
        assert [p.get("pending", False) for p in m["pages"]] == [False, True]
        assert m["pages_base"] == f"/chapters/{job_id}/pages"

    def test_incomplete_manifests_are_not_cacheable(self, api_client: TestClient):
        """The reader re-fetches the same URL on a timer.

        A heuristically-cached response would freeze the chapter at the
        batch it first saw.
        """
        job_id = _create_job(api_client)
        _seed_partial(api_client, job_id)
        r = api_client.get(f"/chapters/{job_id}/manifest")
        assert r.headers["cache-control"] == "no-store"

    def test_409_while_detecting_with_nothing_published_yet(
        self, api_client: TestClient
    ):
        job_id = _create_job(api_client)
        registry: JobRegistry = api_client.app.state.registry
        asyncio.run(
            registry.update(job_id, state=JobState.detecting, message="Detecting…")
        )
        r = api_client.get(f"/chapters/{job_id}/manifest")
        assert r.status_code == 409
        assert r.json()["status"]["state"] == "detecting"

    def test_failed_job_is_refused_even_with_partial_batches(
        self, api_client: TestClient
    ):
        """A failed job's manifest can never complete.

        Serving it would leave the reader polling forever instead of
        showing the error.
        """
        job_id = _create_job(api_client)
        _seed_partial(api_client, job_id)
        registry: JobRegistry = api_client.app.state.registry
        asyncio.run(
            registry.update(job_id, state=JobState.failed, message="Detection died.")
        )

        r = api_client.get(f"/chapters/{job_id}/manifest")
        assert r.status_code == 409
        assert r.json()["status"]["state"] == "failed"


def _seed_partial(api_client: TestClient, job_id: str) -> None:
    """Two-page chapter with only the first page detected, job still running."""
    registry: JobRegistry = api_client.app.state.registry
    registry.storage.put_bytes(
        keys.manifest_key(job_id),
        json.dumps(
            {
                "chapter": "1",
                "pages_base": "pages",
                "complete": False,
                "batch_size": 1,
                "pages": [
                    {
                        "image": "001.webp",
                        "width": 800,
                        "height": 1200,
                        "panels": [],
                        "boxes": [],
                    },
                    {
                        "image": "002.webp",
                        "width": 800,
                        "height": 1200,
                        "panels": [],
                        "boxes": [],
                        "pending": True,
                    },
                ],
            }
        ).encode(),
        "application/json",
    )
    asyncio.run(
        registry.update(job_id, state=JobState.detecting, message="Detecting…")
    )


class TestPageImage:
    def test_404_unknown_job(self, api_client: TestClient):
        r = api_client.get("/chapters/nope/pages/001.webp")
        assert r.status_code == 404

    def test_404_missing_file(self, api_client: TestClient):
        job_id = _create_job(api_client)
        _make_ready(api_client, job_id)
        r = api_client.get(f"/chapters/{job_id}/pages/002.webp")
        assert r.status_code == 404

    def test_serves_page_bytes_with_cache_header(
        self, api_client: TestClient
    ):
        job_id = _create_job(api_client)
        _make_ready(api_client, job_id)
        r = api_client.get(f"/chapters/{job_id}/pages/001.webp")
        assert r.status_code == 200
        assert r.content == b"fake-webp-bytes"
        assert "immutable" in r.headers["cache-control"]

    def test_redirects_when_the_backend_can_presign(
        self, api_client: TestClient, monkeypatch: pytest.MonkeyPatch
    ):
        """The branch that actually ships.

        Against Spaces the API hands back a signed URL instead of bytes,
        so the bucket stays private and no page data flows through the
        API. The local backend returns None from presigned_url and never
        takes this path, so it has to be forced here.
        """
        job_id = _create_job(api_client)
        _make_ready(api_client, job_id)

        registry: JobRegistry = api_client.app.state.registry
        signed = "https://smart-vanga-reader.ams3.digitaloceanspaces.com/x?sig=abc"
        monkeypatch.setattr(
            registry.storage, "presigned_url", lambda key, ttl: signed
        )

        r = api_client.get(f"/chapters/{job_id}/pages/001.webp", follow_redirects=False)
        assert r.status_code == 307
        assert r.headers["location"] == signed
        # The redirect must be cacheable (for less than the signature's
        # lifetime), or the reader's page preloading is defeated: every
        # request would mint a fresh signed URL and thus a cache miss.
        ttl = api_client.app.state.settings.presigned_ttl_seconds
        assert r.headers["cache-control"] == f"private, max-age={ttl // 2}"

    def test_presign_is_scoped_to_the_requested_job(
        self, api_client: TestClient, monkeypatch: pytest.MonkeyPatch
    ):
        """The signed key must be built from the job in the path.

        A signed URL is a bearer token for one object — signing the wrong
        key would hand a reader access to another job's pages.
        """
        job_id = _create_job(api_client)
        _make_ready(api_client, job_id)

        registry: JobRegistry = api_client.app.state.registry
        seen: list[str] = []

        def _capture(key: str, ttl: int) -> str:
            seen.append(key)
            return "https://example.invalid/signed"

        monkeypatch.setattr(registry.storage, "presigned_url", _capture)
        api_client.get(f"/chapters/{job_id}/pages/001.webp", follow_redirects=False)

        assert seen == [keys.page_key(job_id, "001.webp")]

    def test_rejects_path_traversal(self, api_client: TestClient):
        job_id = _create_job(api_client)
        _make_ready(api_client, job_id)
        r = api_client.get(f"/chapters/{job_id}/pages/..%2Fmanifest.json")
        # 400 (our validator) or 404 (starlette normalizes) — never 200.
        assert r.status_code in (400, 404)
        assert r.headers.get("content-type", "").startswith(
            ("application/json", "text/plain")
        )

    def test_rejects_disallowed_extension(self, api_client: TestClient):
        job_id = _create_job(api_client)
        _make_ready(api_client, job_id)
        r = api_client.get(f"/chapters/{job_id}/pages/status.json")
        assert r.status_code == 400
