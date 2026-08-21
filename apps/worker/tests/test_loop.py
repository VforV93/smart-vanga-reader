"""Tests for the claim loop's supervision behaviour.

The loop's whole job is to keep claiming work no matter what one job
did, so the interesting cases are the failure ones: a job that raises,
an API that disappears, a shutdown signal mid-flight.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest
import structlog
from svr_api.schemas import QueuedJob
from svr_worker import main as worker_main
from svr_worker.config import WorkerSettings


class FakeClient:
    """Stands in for ApiClient: hands out a scripted list of claims."""

    def __init__(self, jobs: list[QueuedJob | None]) -> None:
        self._jobs = list(jobs)
        self.reports: list[tuple[str, dict]] = []
        self.claims = 0

    async def claim(self) -> QueuedJob | None:
        self.claims += 1
        if not self._jobs:
            await asyncio.sleep(0.01)
            return None
        return self._jobs.pop(0)

    async def report(self, job_id, update, *, terminal: bool = False) -> None:
        self.reports.append((job_id, update.applied_fields()))


def _settings(**over) -> WorkerSettings:
    return WorkerSettings(
        internal_token="tok", storage="local", warm_model=False, **over
    )


class _Predictor:
    _device = "cpu"
    revision = "test-rev"


@pytest.fixture
def stop() -> asyncio.Event:
    return asyncio.Event()


async def _run(client, settings, stop, run_job):
    """Drive run_forever with a patched run_job, stopping it promptly."""
    import svr_worker.main as m

    original = m.run_job
    m.run_job = run_job
    try:
        task = asyncio.create_task(
            worker_main.run_forever(
                settings=settings,
                client=client,
                storage=object(),
                predictor=_Predictor(),
                stop=stop,
            )
        )
        await asyncio.sleep(0.2)
        stop.set()
        await asyncio.wait_for(task, timeout=3)
    finally:
        m.run_job = original


class TestClaimLoop:
    async def test_processes_claimed_jobs(self, stop: asyncio.Event):
        client = FakeClient([QueuedJob(job_id="a", source_url="https://mk/1")])
        seen: list[str] = []

        async def fake_run_job(*, job_id: str, **_kw) -> None:
            seen.append(job_id)

        await _run(client, _settings(), stop, fake_run_job)
        assert seen == ["a"]

    async def test_reports_the_model_on_claim(self, stop: asyncio.Event):
        """Nothing knows the model until a worker picks the job up."""
        client = FakeClient([QueuedJob(job_id="a", source_url="https://mk/1")])

        async def fake_run_job(**_kw) -> None:
            return None

        await _run(client, _settings(detector="magi_v2_ultra"), stop, fake_run_job)
        models = [u["model"] for _, u in client.reports if "model" in u]
        assert len(models) == 1
        assert models[0].name == "magi_v2_ultra"
        assert models[0].revision == "test-rev"
        assert models[0].device == "cpu"

    async def test_a_failing_job_does_not_stop_the_loop(self, stop: asyncio.Event):
        """One bad chapter must not take the worker down with it."""
        client = FakeClient(
            [
                QueuedJob(job_id="bad", source_url="https://mk/1"),
                QueuedJob(job_id="good", source_url="https://mk/2"),
            ]
        )
        seen: list[str] = []

        async def fake_run_job(*, job_id: str, **_kw) -> None:
            seen.append(job_id)
            if job_id == "bad":
                raise RuntimeError("boom")

        await _run(client, _settings(), stop, fake_run_job)
        assert seen == ["bad", "good"]

    async def test_empty_claims_keep_polling(self, stop: asyncio.Event):
        client = FakeClient([None, None])

        async def fake_run_job(**_kw) -> None:
            return None

        await _run(client, _settings(), stop, fake_run_job)
        assert client.claims >= 2

    async def test_unreachable_api_backs_off_instead_of_crashing(
        self, stop: asyncio.Event
    ):
        """App Platform would restart us into the same outage."""

        class Broken(FakeClient):
            async def claim(self):
                self.claims += 1
                raise httpx.ConnectError("no route to host")

        client = Broken([])

        async def fake_run_job(**_kw) -> None:
            return None

        await _run(
            client, _settings(reconnect_backoff_seconds=0.01), stop, fake_run_job
        )
        assert client.claims >= 2  # retried rather than exiting

    async def test_concurrency_limit_is_respected(self, stop: asyncio.Event):
        """Oversubscribing CPU makes throughput worse, not better."""
        client = FakeClient(
            [QueuedJob(job_id=str(i), source_url="https://mk/1") for i in range(6)]
        )
        active = 0
        peak = 0

        async def fake_run_job(**_kw) -> None:
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(0.05)
            active -= 1

        await _run(client, _settings(worker_concurrency=2), stop, fake_run_job)
        assert peak <= 2

    async def test_shutdown_drains_in_flight_jobs(self):
        """SIGTERM on redeploy: finishing beats abandoning to 'interrupted'."""
        client = FakeClient([QueuedJob(job_id="slow", source_url="https://mk/1")])
        finished: list[str] = []

        async def fake_run_job(*, job_id: str, **_kw) -> None:
            await asyncio.sleep(0.15)
            finished.append(job_id)

        import svr_worker.main as m

        original = m.run_job
        m.run_job = fake_run_job
        stop = asyncio.Event()
        try:
            task = asyncio.create_task(
                worker_main.run_forever(
                    settings=_settings(),
                    client=client,
                    storage=object(),
                    predictor=_Predictor(),
                    stop=stop,
                )
            )
            await asyncio.sleep(0.05)  # job in flight
            stop.set()
            await asyncio.wait_for(task, timeout=3)
        finally:
            m.run_job = original

        assert finished == ["slow"]


class TestModelRevision:
    """ModelInfo exists for traceability, so "unknown" is a failure mode."""

    def test_checkpoint_dir_names_the_revision(self):
        """No detector in the v2 family declares a revision."""
        from pathlib import Path

        from svr_worker import models

        class NoRevision:
            _device = "cpu"

        s = _settings(
            detector="magi_v2_ultra",
            magi_v2_ultra_weights=Path(
                "models/finetune/magi-v2-ultra-merged-v2/step-12000"
            ),
        )
        revision, device = models.describe(NoRevision(), s)
        assert revision == "step-12000"
        assert device == "cpu"

    def test_declared_revision_wins(self):
        from svr_worker import models

        class Declared:
            _device = "cpu"
            revision = "hf-abc1234"

        assert models.describe(Declared(), _settings())[0] == "hf-abc1234"

    def test_unknown_when_there_is_nothing_to_report(self):
        from svr_worker import models

        class Bare:
            _device = None

        s = _settings(detector="magi_v2", device="cpu")
        assert models.describe(Bare(), s) == ("unknown", "cpu")


class TestJobLogContext:
    """A worker log line is useless if it doesn't say which job it is about.

    The pipeline runs stages across `svr.download`, the detectors and
    httpx, none of which take a job id — binding it for the life of the
    task is what makes their output attributable.
    """

    async def test_job_id_is_bound_for_the_duration(self, stop: asyncio.Event):
        client = FakeClient([QueuedJob(job_id="a", source_url="https://mk/1")])
        bound: list[dict] = []

        async def fake_run_job(**_kw) -> None:
            bound.append(structlog.contextvars.get_contextvars())

        await _run(client, _settings(), stop, fake_run_job)
        assert bound == [{"job_id": "a"}]

    async def test_context_is_cleared_after_a_job_fails(self, stop: asyncio.Event):
        """A crashed job must not leave its id labelling the next one."""
        client = FakeClient(
            [
                QueuedJob(job_id="bad", source_url="https://mk/1"),
                QueuedJob(job_id="good", source_url="https://mk/2"),
            ]
        )
        bound: list[dict] = []

        async def fake_run_job(*, job_id: str, **_kw) -> None:
            bound.append(structlog.contextvars.get_contextvars())
            if job_id == "bad":
                raise RuntimeError("boom")

        await _run(client, _settings(), stop, fake_run_job)
        assert bound == [{"job_id": "bad"}, {"job_id": "good"}]
