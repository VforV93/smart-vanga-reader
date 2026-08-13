"""Tests for JobRegistry — in-memory state, disk persistence, SSE fan-out."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from svr_api.jobs.registry import JobAlreadyExistsError, JobRegistry
from svr_api.schemas import (
    JobError,
    JobProgress,
    JobState,
    JobStatus,
    ModelInfo,
)
from svr_api.storage import LocalStorage


def _model_info() -> ModelInfo:
    return ModelInfo(name="magi_v2", revision="abc1234", device="mps")


@pytest.fixture
def registry(tmp_path: Path) -> JobRegistry:
    # Fast tick so throttle tests don't wait long.
    return JobRegistry(LocalStorage(tmp_path), tick_hz=100.0)


class TestCreate:
    async def test_create_writes_folder_and_status_file(
        self, registry: JobRegistry, tmp_path: Path
    ):
        status = await registry.create(
            job_id="abc123",
            source_url="https://mangakatana.com/manga/x.1/c1",
            model=_model_info(),
            pipeline_version="0.0.1",
        )
        assert status.state == JobState.queued
        assert status.message == "Starting…"
        assert status.created_at == status.updated_at
        assert status.finished_at is None

        job_dir = tmp_path / "jobs" / "abc123"
        assert job_dir.is_dir()
        assert (job_dir / "status.json").exists()

        on_disk = json.loads((job_dir / "status.json").read_text())
        assert on_disk["job_id"] == "abc123"
        assert on_disk["state"] == "queued"

    async def test_create_twice_same_id_raises(self, registry: JobRegistry):
        kwargs = dict(
            job_id="dup",
            source_url="https://mangakatana.com/manga/x.1/c1",
            model=_model_info(),
            pipeline_version="0.0.1",
        )
        await registry.create(**kwargs)
        with pytest.raises(JobAlreadyExistsError):
            await registry.create(**kwargs)


class TestUpdate:
    async def _seed(self, registry: JobRegistry) -> JobStatus:
        return await registry.create(
            job_id="job1",
            source_url="https://mangakatana.com/manga/x.1/c1",
            model=_model_info(),
            pipeline_version="0.0.1",
        )

    async def test_update_bumps_updated_at_and_persists(
        self, registry: JobRegistry, tmp_path: Path
    ):
        initial = await self._seed(registry)
        await asyncio.sleep(0.001)
        new = await registry.update(
            "job1",
            state=JobState.downloading,
            message="Downloading page 1 of 24…",
            progress=JobProgress(current=1, total=24),
        )
        assert new.state == JobState.downloading
        assert new.message == "Downloading page 1 of 24…"
        assert new.progress.current == 1
        assert new.updated_at > initial.updated_at

        on_disk = json.loads((tmp_path / "jobs" / "job1" / "status.json").read_text())
        assert on_disk["state"] == "downloading"
        assert on_disk["progress"] == {"current": 1, "total": 24}

    async def test_transition_to_terminal_sets_finished_at(self, registry: JobRegistry):
        await self._seed(registry)
        new = await registry.update("job1", state=JobState.ready, message="Ready!")
        assert new.finished_at is not None
        assert new.finished_at == new.updated_at

    async def test_transition_to_failed_stores_error(self, registry: JobRegistry):
        await self._seed(registry)
        err = JobError(code="download_failed", message="page 3 gave 403")
        new = await registry.update(
            "job1",
            state=JobState.failed,
            message="page 3 gave 403",
            error=err,
        )
        assert new.state == JobState.failed
        assert new.error == err
        assert new.finished_at is not None

    async def test_unknown_job_raises(self, registry: JobRegistry):
        with pytest.raises(KeyError):
            await registry.update("nope", message="hi")

    async def test_atomic_write_leaves_no_tmp(
        self, registry: JobRegistry, tmp_path: Path
    ):
        await self._seed(registry)
        await registry.update("job1", state=JobState.downloading, message="…")
        for f in (tmp_path / "jobs" / "job1").iterdir():
            assert not f.name.endswith(".tmp"), f"stray tmp file: {f}"


class TestStateTimings:
    """`state_started_at` + `state_durations_ms` power the FE's ETA."""

    async def _seed(self, registry: JobRegistry) -> JobStatus:
        return await registry.create(
            job_id="timings",
            source_url="https://mangakatana.com/manga/x.1/c1",
            model=_model_info(),
            pipeline_version="0.0.1",
        )

    async def test_create_stamps_state_started_at(self, registry: JobRegistry):
        status = await self._seed(registry)
        assert status.state_started_at == status.created_at
        assert status.state_durations_ms == {}

    async def test_state_transition_records_previous_duration(
        self, registry: JobRegistry
    ):
        created = await self._seed(registry)
        await asyncio.sleep(0.01)
        after = await registry.update(
            "timings", state=JobState.downloading, message="dl"
        )
        # Previous "queued" phase was recorded.
        assert "queued" in after.state_durations_ms
        assert after.state_durations_ms["queued"] >= 10  # slept ≥ 10 ms
        # And the new phase's start timestamp advanced past the create time.
        assert after.state_started_at is not None
        assert after.state_started_at > created.state_started_at

    async def test_progress_only_updates_dont_reset_timer(
        self, registry: JobRegistry
    ):
        await self._seed(registry)
        started = await registry.update(
            "timings", state=JobState.downloading, message="dl"
        )
        await asyncio.sleep(0.01)
        ticked = await registry.update(
            "timings",
            message="Downloading page 2 of 24…",
            progress=JobProgress(current=2, total=24),
        )
        # Same-state progress tick must not restart the phase clock.
        assert ticked.state_started_at == started.state_started_at
        assert "downloading" not in ticked.state_durations_ms

    async def test_multiple_transitions_accumulate(self, registry: JobRegistry):
        await self._seed(registry)
        await registry.update("timings", state=JobState.downloading, message="dl")
        await registry.update("timings", state=JobState.detecting, message="det")
        final = await registry.update("timings", state=JobState.ready, message="done")
        # queued → downloading → detecting → ready: three completed phases.
        assert set(final.state_durations_ms) == {"queued", "downloading", "detecting"}


class TestInterruptionFreezesDuration:
    async def test_interrupted_records_final_phase_duration(self, tmp_path: Path):
        reg1 = JobRegistry(LocalStorage(tmp_path))
        await reg1.create(
            job_id="int1",
            source_url="https://mangakatana.com/manga/x.1/c1",
            model=_model_info(),
            pipeline_version="0.0.1",
        )
        await reg1.update("int1", state=JobState.downloading, message="…")
        await asyncio.sleep(0.01)

        reg2 = JobRegistry(LocalStorage(tmp_path))
        reg2.load_from_storage()
        recovered = reg2.get("int1")
        assert recovered is not None
        # The interrupted-mid-download phase's elapsed time is preserved.
        assert "downloading" in recovered.state_durations_ms
        assert recovered.state_durations_ms["downloading"] >= 10


class TestSubscribe:
    async def _seed(self, registry: JobRegistry) -> JobStatus:
        return await registry.create(
            job_id="jobsse",
            source_url="https://mangakatana.com/manga/x.1/c1",
            model=_model_info(),
            pipeline_version="0.0.1",
        )

    async def test_yields_current_then_updates_then_closes(
        self, registry: JobRegistry
    ):
        await self._seed(registry)
        seen: list[JobStatus] = []

        async def consume() -> None:
            async for s in registry.subscribe("jobsse"):
                seen.append(s)

        task = asyncio.create_task(consume())
        await asyncio.sleep(0)  # let subscribe register its queue

        await registry.update("jobsse", state=JobState.downloading, message="dl")
        await registry.update("jobsse", state=JobState.detecting, message="det")
        await registry.update("jobsse", state=JobState.ready, message="done")

        await asyncio.wait_for(task, timeout=1.0)
        states = [s.state for s in seen]
        assert states == [
            JobState.queued,
            JobState.downloading,
            JobState.detecting,
            JobState.ready,
        ]

    async def test_subscribing_after_terminal_yields_once_and_closes(
        self, registry: JobRegistry
    ):
        await self._seed(registry)
        await registry.update("jobsse", state=JobState.ready, message="done")

        seen: list[JobStatus] = []
        async for s in registry.subscribe("jobsse"):
            seen.append(s)
        assert len(seen) == 1
        assert seen[0].state == JobState.ready

    async def test_multiple_subscribers_all_receive(self, registry: JobRegistry):
        await self._seed(registry)

        async def collect() -> list[JobStatus]:
            out: list[JobStatus] = []
            async for s in registry.subscribe("jobsse"):
                out.append(s)
            return out

        t1 = asyncio.create_task(collect())
        t2 = asyncio.create_task(collect())
        await asyncio.sleep(0)  # let both register

        await registry.update("jobsse", state=JobState.downloading, message="dl")
        await registry.update("jobsse", state=JobState.ready, message="done")

        out1, out2 = await asyncio.gather(
            asyncio.wait_for(t1, 1.0), asyncio.wait_for(t2, 1.0)
        )
        assert [s.state for s in out1] == [
            JobState.queued, JobState.downloading, JobState.ready,
        ]
        assert [s.state for s in out2] == [
            JobState.queued, JobState.downloading, JobState.ready,
        ]

    async def test_unknown_job_raises(self, registry: JobRegistry):
        with pytest.raises(KeyError):
            async for _ in registry.subscribe("nope"):
                pass


class TestLoadFromStorage:
    async def test_recovers_ready_job(self, tmp_path: Path):
        reg1 = JobRegistry(LocalStorage(tmp_path))
        await reg1.create(
            job_id="ready1",
            source_url="https://mangakatana.com/manga/x.1/c1",
            model=_model_info(),
            pipeline_version="0.0.1",
        )
        await reg1.update("ready1", state=JobState.ready, message="Ready!")

        reg2 = JobRegistry(LocalStorage(tmp_path))
        reg2.load_from_storage()
        recovered = reg2.get("ready1")
        assert recovered is not None
        assert recovered.state == JobState.ready

    async def test_marks_non_terminal_as_interrupted(self, tmp_path: Path):
        reg1 = JobRegistry(LocalStorage(tmp_path))
        await reg1.create(
            job_id="mid",
            source_url="https://mangakatana.com/manga/x.1/c1",
            model=_model_info(),
            pipeline_version="0.0.1",
        )
        await reg1.update("mid", state=JobState.downloading, message="…")

        reg2 = JobRegistry(LocalStorage(tmp_path))
        reg2.load_from_storage()
        recovered = reg2.get("mid")
        assert recovered is not None
        assert recovered.state == JobState.failed
        assert recovered.error is not None
        assert recovered.error.code == "interrupted"
        assert recovered.finished_at is not None
        # And persisted the downgrade to disk too.
        on_disk = json.loads((tmp_path / "jobs" / "mid" / "status.json").read_text())
        assert on_disk["state"] == "failed"

    async def test_ignores_malformed_status_json(self, tmp_path: Path):
        job_dir = tmp_path / "jobs" / "bad"
        job_dir.mkdir(parents=True)
        (job_dir / "status.json").write_text("{not json")
        reg = JobRegistry(LocalStorage(tmp_path))
        reg.load_from_storage()
        assert reg.get("bad") is None
