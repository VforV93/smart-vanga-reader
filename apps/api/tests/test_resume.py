"""Half a chapter is still most of a chapter.

A chapter that published a manifest has its pages and some of its
predictions in storage. Two events used to throw all of that away:

* the reader coming back to a chapter that was dropped, which rebuilt
  from page one after a `delete_prefix` that costs a network round-trip
  per object — measured at 11s of held `create_lock` on a real chapter,
  blocking every other submission behind it;
* an API restart, which downgraded every non-terminal job to
  `interrupted` regardless of what it had already produced.

Both now re-queue as continuations instead. The worker rebuilds scratch
from storage and derives its position from the predictions there, so
neither path needs a cursor.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from svr_api.jobs import keys
from svr_api.jobs.registry import JobRegistry
from svr_api.schemas import JobState
from svr_api.storage import LocalStorage

_URL = "https://mangakatana.com/manga/boku-no-hero-academia.551/c{}"


def _publish(client: TestClient, job_id: str) -> None:
    """Stand in for the worker having completed a detection batch."""
    client.app.state.registry.storage.put_bytes(
        keys.manifest_key(job_id), b'{"pages": []}', "application/json"
    )


def _drop(client: TestClient, job_id: str) -> None:
    """Take the job through the abandonment path, as a claim would."""
    client.app.state.registry._last_interest[job_id] = 0.0
    client.get("/internal/jobs/next?wait=0.2", headers=_AUTH)


_AUTH = {"Authorization": "Bearer test-internal-token"}


class TestResumeOnReturn:
    def _dropped_mid_chapter(self, client: TestClient) -> str:
        job_id = client.post("/chapters", json={"url": _URL.format(1)}).json()["job_id"]
        _publish(client, job_id)
        _drop(client, job_id)
        assert client.get(f"/jobs/{job_id}").json()["error"]["code"] == "abandoned"
        return job_id

    def test_returning_resumes_rather_than_rebuilding(self, api_client: TestClient):
        job_id = self._dropped_mid_chapter(api_client)

        r = api_client.post("/chapters", json={"url": _URL.format(1)})

        assert r.status_code == 200
        assert r.json()["job_id"] == job_id  # same job, not a fresh one
        assert r.json()["state"] == "detecting"
        assert r.json()["error"] is None

    def test_the_work_already_done_is_not_deleted(self, api_client: TestClient):
        """The whole point. `delete_prefix` is what this path avoids."""
        job_id = self._dropped_mid_chapter(api_client)

        api_client.post("/chapters", json={"url": _URL.format(1)})

        assert api_client.app.state.registry.storage.exists(keys.manifest_key(job_id))

    def test_it_comes_back_as_a_continuation(self, api_client: TestClient):
        job_id = self._dropped_mid_chapter(api_client)

        api_client.post("/chapters", json={"url": _URL.format(1)})

        r = api_client.get("/internal/jobs/next?wait=1", headers=_AUTH)
        assert r.json()["job_id"] == job_id
        assert r.json()["resume"] is True

    def test_a_fresh_chapter_still_outranks_it(self, api_client: TestClient):
        """It is already openable; someone else's chapter is not (§4.17)."""
        resumed = self._dropped_mid_chapter(api_client)
        api_client.post("/chapters", json={"url": _URL.format(1)})
        fresh = api_client.post("/chapters", json={"url": _URL.format(2)}).json()[
            "job_id"
        ]

        first = api_client.get("/internal/jobs/next?wait=1", headers=_AUTH)
        second = api_client.get("/internal/jobs/next?wait=1", headers=_AUTH)

        assert first.json()["job_id"] == fresh
        assert second.json()["job_id"] == resumed

    def test_nothing_published_still_rebuilds(self, api_client: TestClient):
        """No manifest means no pages and no predictions — nothing to resume."""
        job_id = api_client.post("/chapters", json={"url": _URL.format(1)}).json()[
            "job_id"
        ]
        _drop(api_client, job_id)

        r = api_client.post("/chapters", json={"url": _URL.format(1)})

        assert r.status_code == 202  # a fresh job, from the top
        assert r.json()["state"] == "queued"
        assert api_client.get("/internal/jobs/next?wait=1", headers=_AUTH).json()[
            "resume"
        ] is False

    def test_the_handoff_budget_resets(self, api_client: TestClient):
        """It bounds one reading session, and this is a new one."""
        job_id = self._dropped_mid_chapter(api_client)
        api_client.app.state.registry._handoffs[job_id] = 99

        api_client.post("/chapters", json={"url": _URL.format(1)})

        assert api_client.app.state.registry.handoffs(job_id) == 0

    def test_a_resumed_job_is_not_reaped_while_it_waits(self, api_client: TestClient):
        """It is `detecting` with no owner, which used to mean "dead worker"."""
        job_id = self._dropped_mid_chapter(api_client)
        api_client.post("/chapters", json={"url": _URL.format(1)})

        assert job_id in api_client.app.state.queue.pending_ids()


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
            job_id=job_id, source_url=_URL.format(1), pipeline_version="0.0.1"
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
