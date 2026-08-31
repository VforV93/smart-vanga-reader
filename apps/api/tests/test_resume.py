"""Half a chapter is still most of a chapter.

A chapter that published a manifest has its pages and some of its
predictions in storage, and an API restart used to downgrade every
non-terminal job to ``interrupted`` regardless of what it had already
produced. `load_from_storage` re-queues it as a continuation instead:
the worker rebuilds scratch from storage and derives its position from
the predictions there, so no cursor is needed.

The other resume entry point — the reader returning to a dropped
chapter and resubmitting it — now goes through the upload negotiation,
and lives in ``test_ingestion.py``.
"""

from __future__ import annotations

import pytest
from svr_api.jobs import keys
from svr_api.jobs.registry import JobRegistry
from svr_api.schemas import ChapterMeta, JobState
from svr_api.storage import LocalStorage


class TestResumeOnRestart:
    """`load_from_storage` decides what survives a redeploy."""

    @pytest.fixture
    def storage(self, tmp_path) -> LocalStorage:
        return LocalStorage(tmp_path)

    async def _seed(
        self, storage: LocalStorage, job_id: str, state: JobState, *, manifest: bool
    ) -> None:
        registry = JobRegistry(storage, tick_hz=100.0)
        await registry.create(
            job_id=job_id,
            chapter=ChapterMeta(series="Test", chapter="1"),
            pipeline_version="0.0.1",
        )
        if state is not JobState.queued:
            await registry.update(job_id, state=state, message="working")
        if manifest:
            storage.put_bytes(
                keys.manifest_key(job_id), b'{"pages": []}', "application/json"
            )

    async def test_a_published_chapter_is_re_queued(self, storage: LocalStorage):
        await self._seed(storage, "j1", JobState.detecting, manifest=True)

        resumable = JobRegistry(storage, tick_hz=100.0).load_from_storage()

        assert [j.job_id for j in resumable] == ["j1"]
        assert resumable[0].resume is True

    async def test_it_keeps_its_state_rather_than_failing(self, storage: LocalStorage):
        """A reader mid-chapter must not be shown an error by a redeploy."""
        await self._seed(storage, "j1", JobState.detecting, manifest=True)

        fresh = JobRegistry(storage, tick_hz=100.0)
        fresh.load_from_storage()

        assert fresh.get("j1").state == JobState.detecting
        assert fresh.get("j1").error is None

    async def test_an_unpublished_job_is_still_interrupted(
        self, storage: LocalStorage
    ):
        """Nothing durable to resume from, so the old behaviour stands."""
        await self._seed(storage, "j2", JobState.downloading, manifest=False)

        fresh = JobRegistry(storage, tick_hz=100.0)
        assert fresh.load_from_storage() == []
        assert fresh.get("j2").error.code == "interrupted"

    async def test_a_terminal_job_is_left_alone(self, storage: LocalStorage):
        await self._seed(storage, "j3", JobState.ready, manifest=True)

        fresh = JobRegistry(storage, tick_hz=100.0)
        assert fresh.load_from_storage() == []
        assert fresh.get("j3").state == JobState.ready

    async def test_interest_is_seeded_so_a_ghost_is_still_dropped(
        self, storage: LocalStorage
    ):
        """Nobody may come back. Without a timestamp `is_abandoned` fails
        open forever, and the chapter would panel itself for an empty room."""
        await self._seed(storage, "j1", JobState.detecting, manifest=True)

        fresh = JobRegistry(storage, tick_hz=100.0)
        fresh.load_from_storage()

        assert "j1" in fresh._last_interest
        fresh._last_interest["j1"] = 0.0
        assert fresh.is_abandoned("j1", 90) is True
