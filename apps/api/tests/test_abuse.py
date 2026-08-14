"""Tests for submission limiting, queue bounds, and stale-cache recovery.

These protect the two things a public deploy actually exposes: the
in-memory job queue (unbounded, so anyone could fill it and starve real
submissions) and the worker's CPU. Storage is not the pressure point —
the bucket holds ~27k chapters and one worker cannot fill it.
"""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient
from svr_api.jobs import keys
from svr_api.jobs.registry import JobRegistry
from svr_api.ratelimit import RateLimiter, TokenBucket
from svr_api.schemas import JobState

_URL = "https://mangakatana.com/manga/boku-no-hero-academia.551/c{}"


def _submit(client: TestClient, n: int = 1, **kw):
    return client.post("/chapters", json={"url": _URL.format(n)}, **kw)


class TestSubmitLimit:
    def test_within_budget_is_allowed(
        self, api_client: TestClient, monkeypatch: pytest.MonkeyPatch
    ):
        for i in range(1, 6):
            assert _submit(api_client, i).status_code in (200, 202)

    def test_exhausted_budget_returns_429(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setenv("SVR_SUBMIT_LIMIT", "3")
        monkeypatch.setenv("SVR_DATA_DIR", str(tmp_path))
        monkeypatch.setenv("SVR_STORAGE", "local")
        monkeypatch.setenv("SVR_STORAGE_PREFIX", "")
        monkeypatch.setenv("SVR_INTERNAL_TOKEN", "t")
        from svr_api.config import get_settings

        get_settings.cache_clear()
        from svr_api.main import create_app

        with TestClient(create_app()) as c:
            codes = [_submit(c, i).status_code for i in range(1, 6)]
        assert codes[:3] == [202, 202, 202]
        assert codes[3:] == [429, 429]

    def test_429_carries_retry_after(self, tmp_path, monkeypatch: pytest.MonkeyPatch):
        monkeypatch.setenv("SVR_SUBMIT_LIMIT", "1")
        monkeypatch.setenv("SVR_DATA_DIR", str(tmp_path))
        monkeypatch.setenv("SVR_STORAGE", "local")
        monkeypatch.setenv("SVR_STORAGE_PREFIX", "")
        monkeypatch.setenv("SVR_INTERNAL_TOKEN", "t")
        from svr_api.config import get_settings

        get_settings.cache_clear()
        from svr_api.main import create_app

        with TestClient(create_app()) as c:
            _submit(c, 1)
            r = _submit(c, 2)
        assert r.status_code == 429
        assert int(r.headers["retry-after"]) >= 1
        assert r.json()["detail"]["code"] == "rate_limited"

    def test_rejected_submission_creates_no_job(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ):
        """A throttled request must not leave a status.json behind."""
        monkeypatch.setenv("SVR_SUBMIT_LIMIT", "1")
        monkeypatch.setenv("SVR_DATA_DIR", str(tmp_path))
        monkeypatch.setenv("SVR_STORAGE", "local")
        monkeypatch.setenv("SVR_STORAGE_PREFIX", "")
        monkeypatch.setenv("SVR_INTERNAL_TOKEN", "t")
        from svr_api.config import get_settings

        get_settings.cache_clear()
        from svr_api.main import create_app

        with TestClient(create_app()) as c:
            _submit(c, 1)
            _submit(c, 2)
            registry: JobRegistry = c.app.state.registry
            assert len(list(registry.storage.list_prefix(keys.JOBS_ROOT))) == 1


class TestQueueBound:
    def test_full_queue_returns_503(self, tmp_path, monkeypatch: pytest.MonkeyPatch):
        """The queue lives in memory; unbounded growth is the real DoS."""
        monkeypatch.setenv("SVR_MAX_QUEUE_DEPTH", "2")
        monkeypatch.setenv("SVR_SUBMIT_LIMIT", "100")
        monkeypatch.setenv("SVR_DATA_DIR", str(tmp_path))
        monkeypatch.setenv("SVR_STORAGE", "local")
        monkeypatch.setenv("SVR_STORAGE_PREFIX", "")
        monkeypatch.setenv("SVR_INTERNAL_TOKEN", "t")
        from svr_api.config import get_settings

        get_settings.cache_clear()
        from svr_api.main import create_app

        with TestClient(create_app()) as c:
            codes = [_submit(c, i).status_code for i in range(1, 5)]
            r = _submit(c, 9)
        assert codes[:2] == [202, 202]
        assert r.status_code == 503
        assert r.json()["detail"]["code"] == "queue_full"

    def test_draining_the_queue_admits_again(
        self, tmp_path, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setenv("SVR_MAX_QUEUE_DEPTH", "1")
        monkeypatch.setenv("SVR_SUBMIT_LIMIT", "100")
        monkeypatch.setenv("SVR_DATA_DIR", str(tmp_path))
        monkeypatch.setenv("SVR_STORAGE", "local")
        monkeypatch.setenv("SVR_STORAGE_PREFIX", "")
        monkeypatch.setenv("SVR_INTERNAL_TOKEN", "t")
        from svr_api.config import get_settings

        get_settings.cache_clear()
        from svr_api.main import create_app

        with TestClient(create_app()) as c:
            assert _submit(c, 1).status_code == 202
            assert _submit(c, 2).status_code == 503
            # A worker claims the queued job, freeing a slot.
            c.get("/internal/jobs/next?wait=1", headers={"Authorization": "Bearer t"})
            assert _submit(c, 3).status_code == 202


class TestBodySizeCap:
    def test_oversized_body_is_refused(self, api_client: TestClient):
        r = api_client.post(
            "/chapters",
            content=b"x" * (64 * 1024 + 1),
            headers={"Content-Type": "application/json"},
        )
        assert r.status_code == 413
        assert r.json()["detail"]["code"] == "request_too_large"

    def test_normal_body_passes(self, api_client: TestClient):
        assert _submit(api_client, 1).status_code == 202


class TestStaleCache:
    """A cached `ready` job whose artifacts are gone must not be served.

    Found while testing Phase 2: deleting a job's objects under a running
    API left the in-memory entry claiming `ready`, so every manifest
    request 500'd until a restart.
    """

    def _make_ready(self, client: TestClient, job_id: str) -> JobRegistry:
        registry: JobRegistry = client.app.state.registry
        registry.storage.put_bytes(
            keys.manifest_key(job_id), b'{"chapter":"1","pages":[]}', "application/json"
        )
        asyncio.run(registry.update(job_id, state=JobState.ready, message="Ready!"))
        return registry

    def test_manifest_404s_and_evicts_when_artifacts_vanish(
        self, api_client: TestClient
    ):
        job_id = _submit(api_client, 1).json()["job_id"]
        registry = self._make_ready(api_client, job_id)
        assert api_client.get(f"/chapters/{job_id}/manifest").status_code == 200

        registry.storage.delete_prefix(keys.job_prefix(job_id))

        r = api_client.get(f"/chapters/{job_id}/manifest")
        assert r.status_code == 404          # not the old 500
        assert registry.get(job_id) is None  # and forgotten

    def test_resubmitting_after_a_sweep_rebuilds(self, api_client: TestClient):
        """The user-visible half: pasting the URL again must work."""
        job_id = _submit(api_client, 1).json()["job_id"]
        registry = self._make_ready(api_client, job_id)
        registry.storage.delete_prefix(keys.job_prefix(job_id))

        r = _submit(api_client, 1)
        assert r.status_code == 202  # fresh job, not a 200 cache hit
        assert r.json()["state"] == "queued"

    def test_intact_ready_job_still_cache_hits(self, api_client: TestClient):
        job_id = _submit(api_client, 1).json()["job_id"]
        self._make_ready(api_client, job_id)
        r = _submit(api_client, 1)
        assert r.status_code == 200
        assert r.json()["state"] == "ready"

    def test_non_ready_jobs_skip_the_check(self, api_client: TestClient):
        """A queued job has no manifest yet; that is not staleness."""
        job_id = _submit(api_client, 1).json()["job_id"]
        r = _submit(api_client, 1)
        assert r.status_code == 200
        assert r.json()["job_id"] == job_id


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
