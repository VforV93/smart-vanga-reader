"""Tests for the worker's half of the API protocol.

Driven through ``httpx.MockTransport`` so the request/response contract
is asserted directly, with no server involved.
"""

from __future__ import annotations

import httpx
import pytest
from svr_api.schemas import JobProgress, JobState, JobStatusUpdate
from svr_worker.client import ApiClient


def _client(handler) -> ApiClient:
    transport = httpx.MockTransport(handler)
    return ApiClient(
        base_url="http://api.test",
        token="tok",
        claim_wait_seconds=1.0,
        client=httpx.AsyncClient(
            transport=transport, headers={"Authorization": "Bearer tok"}
        ),
    )


class TestClaim:
    async def test_204_means_no_work(self):
        c = _client(lambda r: httpx.Response(204))
        assert await c.claim() is None

    async def test_200_returns_the_job(self):
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200, json={"job_id": "abc", "source_url": "https://mk/c1"}
            )

        job = await _client(handler).claim()
        assert job is not None
        assert job.job_id == "abc"
        assert job.source_url == "https://mk/c1"

    async def test_sends_the_bearer_token(self):
        seen: list[str | None] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.headers.get("authorization"))
            return httpx.Response(204)

        await _client(handler).claim()
        assert seen == ["Bearer tok"]

    async def test_long_poll_wait_is_passed_through(self):
        seen: list[str | None] = []

        def handler(request: httpx.Request) -> httpx.Response:
            seen.append(request.url.params.get("wait"))
            return httpx.Response(204)

        await _client(handler).claim()
        assert seen == ["1.0"]

    async def test_server_error_propagates(self):
        """A broken API must not look like an empty queue."""
        c = _client(lambda r: httpx.Response(500))
        with pytest.raises(httpx.HTTPStatusError):
            await c.claim()


class TestReport:
    async def test_sends_only_the_fields_that_were_set(self):
        """Omission means "leave alone" — the API applies what we send."""
        bodies: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            import json

            bodies.append(json.loads(request.content))
            return httpx.Response(200, json={})

        c = _client(handler)
        await c.report("j1", JobStatusUpdate(message="hi"))
        assert bodies == [{"message": "hi"}]

    async def test_explicit_none_is_transmitted(self):
        """Clearing progress at a phase boundary must reach the API."""
        bodies: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            import json

            bodies.append(json.loads(request.content))
            return httpx.Response(200, json={})

        c = _client(handler)
        await c.report(
            "j1", JobStatusUpdate(state=JobState.detecting, progress=None)
        )
        assert bodies == [{"state": "detecting", "progress": None}]

    async def test_nested_models_serialise(self):
        bodies: list[dict] = []

        def handler(request: httpx.Request) -> httpx.Response:
            import json

            bodies.append(json.loads(request.content))
            return httpx.Response(200, json={})

        await _client(handler).report(
            "j1", JobStatusUpdate(progress=JobProgress(current=2, total=9))
        )
        assert bodies == [{"progress": {"current": 2, "total": 9}}]

    async def test_progress_failure_is_swallowed(self):
        """A dropped progress tick is cosmetic; killing the job is not."""
        c = _client(lambda r: httpx.Response(500))
        await c.report("j1", JobStatusUpdate(message="tick"))  # must not raise

    async def test_terminal_report_is_retried(self, monkeypatch: pytest.MonkeyPatch):
        """Losing a terminal report strands the job until the API restarts."""
        import svr_worker.client as client_mod

        async def _no_sleep(_seconds: float) -> None:
            return None

        monkeypatch.setattr(client_mod.asyncio, "sleep", _no_sleep)

        attempts = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            return httpx.Response(200 if attempts >= 3 else 500, json={})

        await _client(handler).report(
            "j1", JobStatusUpdate(state=JobState.ready), terminal=True
        )
        assert attempts == 3

    async def test_terminal_report_gives_up_eventually(
        self, monkeypatch: pytest.MonkeyPatch
    ):
        """Retrying forever would wedge the worker on one dead job."""
        import svr_worker.client as client_mod

        async def _no_sleep(_seconds: float) -> None:
            return None

        monkeypatch.setattr(client_mod.asyncio, "sleep", _no_sleep)

        attempts = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            return httpx.Response(500)

        await _client(handler).report(
            "j1", JobStatusUpdate(state=JobState.failed), terminal=True
        )
        assert attempts == client_mod._TERMINAL_REPORT_ATTEMPTS
