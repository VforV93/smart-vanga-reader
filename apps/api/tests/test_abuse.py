"""Tests for the abuse protections that are not ingestion-specific.

The app is public, so the request-size cap, the client-IP resolution
the rate limiter keys on, and the token bucket itself are all load
bearing. Their mechanisms are exercised directly here; the submission
budget and the queue-depth bound are tested through the route that
enforces them, in ``test_ingestion.py``.
"""

from __future__ import annotations

from functools import partial

import pytest
from fastapi.testclient import TestClient
from svr_api.jobs import keys
from svr_api.jobs.registry import JobRegistry
from svr_api.ratelimit import RateLimiter, TokenBucket
from svr_api.schemas import JobState

from .conftest import enqueue


class TestBodySizeCap:
    def test_oversized_body_is_refused(self, api_client: TestClient):
        cap = api_client.app.state.settings.max_request_bytes
        r = api_client.post(
            "/chapters",
            content=b"x" * (cap + 1),
            headers={"Content-Type": "application/json"},
        )
        assert r.status_code == 413
        assert r.json()["detail"]["code"] == "request_too_large"

    def test_a_normal_body_reaches_the_route(self, api_client: TestClient):
        """413 is the middleware; 422 means the request got past it."""
        r = api_client.post("/chapters", json={"pages": [], "chapter": {}})
        assert r.status_code == 422

    def test_the_largest_legal_submission_fits(self, api_client: TestClient):
        """The cap is sized on this body, so it has to hold one.

        A full-length submission with generous filenames is the biggest
        request the API takes that is not a page upload. If it does not
        fit, every long chapter fails as `request_too_large` with
        nothing to suggest the size is why.
        """
        settings = api_client.app.state.settings
        body = {
            "chapter": {"series": "S" * 200, "chapter": "1", "filename": "f" * 200},
            "pages": [
                {
                    "hash": f"{i:064x}",
                    "name": f"{'page' * 25}_{i:04d}.webp",
                    "width": 1600,
                    "height": 2300,
                }
                for i in range(settings.max_pages_per_chapter)
            ],
        }
        assert api_client.post("/chapters", json=body).status_code == 202


class TestStaleArtifacts:
    """A cached `ready` job whose artifacts are gone must not be served.

    Found while testing Phase 2: deleting a job's objects under a running
    API left the in-memory entry claiming `ready`, so every manifest
    request 500'd until a restart.
    """

    def test_manifest_404s_and_evicts_when_artifacts_vanish(
        self, api_client: TestClient
    ):
        job_id = enqueue(api_client)
        registry: JobRegistry = api_client.app.state.registry
        registry.storage.put_bytes(
            keys.manifest_key(job_id), b'{"chapter":"1","pages":[]}', "application/json"
        )
        api_client.portal.call(
            partial(registry.update, job_id, state=JobState.ready, message="Ready!")
        )
        assert api_client.get(f"/chapters/{job_id}/manifest").status_code == 200

        registry.storage.delete_prefix(keys.job_prefix(job_id))

        r = api_client.get(f"/chapters/{job_id}/manifest")
        assert r.status_code == 404          # not the old 500
        assert registry.get(job_id) is None  # and forgotten


class TestClientIdentity:
    """X-Forwarded-For resolution — where the limiter twice went wrong.

    Chains below are the ones actually observed against the deployed app:
    Cloudflare appends the client IP, then App Platform's ingress appends
    Cloudflare's edge IP, so the client sits two from the right.
    """

    def _ip(self, headers: dict, hops: int = 2) -> str:
        from starlette.datastructures import Headers
        from svr_api.ratelimit import client_ip

        class _Req:
            def __init__(self):
                self.headers = Headers(headers)
                self.client = type("C", (), {"host": "100.127.8.131"})()

        return client_ip(_Req(), hops)

    def test_observed_production_chain(self):
        assert self._ip({"x-forwarded-for": "79.34.13.174,172.69.68.176"}) == (
            "79.34.13.174"
        )

    def test_varying_edge_ip_resolves_to_one_client(self):
        """The bug that silently disabled the limit.

        Cloudflare's edge address is public AND differs per request, so
        any rule keying on the rightmost entry — or on the rightmost
        *routable* entry — gave every request its own bucket.
        """
        seen = {
            self._ip({"x-forwarded-for": f"79.34.13.174,{edge}"})
            for edge in ("172.69.68.176", "162.158.129.25", "172.71.114.104")
        }
        assert seen == {"79.34.13.174"}

    def test_a_forged_prefix_does_not_win(self):
        assert self._ip(
            {"x-forwarded-for": "1.2.3.4,79.34.13.174,172.70.216.4"}
        ) == "79.34.13.174"

    def test_a_forged_multi_entry_prefix_does_not_win(self):
        assert self._ip(
            {"x-forwarded-for": "8.8.8.8, 9.9.9.9,79.34.13.174,172.70.216.4"}
        ) == "79.34.13.174"

    def test_short_chain_clamps_to_the_leftmost(self):
        """Fewer hops than configured must not index off the front."""
        assert self._ip({"x-forwarded-for": "79.34.13.174"}) == "79.34.13.174"

    def test_single_hop_topology(self):
        assert self._ip({"x-forwarded-for": "1.2.3.4,79.34.13.174"}, hops=1) == (
            "79.34.13.174"
        )

    def test_falls_back_to_the_peer_without_the_header(self):
        assert self._ip({}) == "100.127.8.131"


class TestTokenBucket:
    def test_allows_a_burst_up_to_capacity(self):
        limiter = RateLimiter(capacity=3, per_seconds=3600)
        assert [limiter.allow("a") for _ in range(4)] == [True, True, True, False]

    def test_clients_are_independent(self):
        limiter = RateLimiter(capacity=1, per_seconds=3600)
        assert limiter.allow("a") is True
        assert limiter.allow("b") is True   # b must not pay for a
        assert limiter.allow("a") is False

    def test_refills_over_time(self, monkeypatch: pytest.MonkeyPatch):
        bucket = TokenBucket(1.0)
        assert bucket.take(capacity=1.0, rate=1.0) is True
        assert bucket.take(capacity=1.0, rate=1.0) is False
        bucket.updated -= 2.0  # simulate two seconds passing
        assert bucket.take(capacity=1.0, rate=1.0) is True

    def test_tracking_is_bounded(self):
        """The limiter must not become the leak it prevents."""
        from svr_api.ratelimit import _MAX_TRACKED_CLIENTS

        limiter = RateLimiter(capacity=1, per_seconds=3600)
        for i in range(_MAX_TRACKED_CLIENTS + 50):
            limiter.allow(f"client-{i}")
        assert len(limiter._buckets) <= _MAX_TRACKED_CLIENTS
