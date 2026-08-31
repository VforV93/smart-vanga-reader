"""The negotiate-then-upload ingestion protocol (§4.9).

`POST /chapters` is a negotiation: the client declares the pages it
holds and the API answers with the subset whose bytes it actually
wants. `PUT /chapters/{id}/pages/{hash}` delivers those, one at a time,
and the chapter queues when the last one lands.

Three things carry the weight here and each has its own class below:
the hash is verified against the body (without which the shared
prediction cache is poisonable), the cache is consulted before anything
is asked for (without which the pivot costs users an upload per page
they need not send), and exactly one of several racing final uploads
gets to queue the job.
"""

from __future__ import annotations

import hashlib
import json
from functools import partial

from fastapi.testclient import TestClient
from svr_api.jobs import keys
from svr_api.jobs.ids import chapter_id_for
from svr_api.jobs.registry import JobRegistry
from svr_api.ratelimit import RateLimiter
from svr_api.schemas import JobState, QueuedJob

_AUTH = {"Authorization": "Bearer test-internal-token"}


def page_bytes(i: int) -> bytes:
    """A tiny but genuinely PNG-signed page, so sniffing has something."""
    return b"\x89PNG\r\n\x1a\n" + f"page-{i}".encode()


def page_hash(i: int) -> str:
    return hashlib.sha256(page_bytes(i)).hexdigest()


def submission(*, pages: int = 3, chapter: str = "1") -> dict:
    return {
        "chapter": {"series": "Test Series", "chapter": chapter},
        "pages": [
            {
                "hash": page_hash(i),
                "name": f"{i:03d}.png",
                "width": 800,
                "height": 1200,
            }
            for i in range(pages)
        ],
    }


def job_id_of(body: dict) -> str:
    return chapter_id_for([p["hash"] for p in body["pages"]])


def upload(client: TestClient, job_id: str, i: int, *, data: bytes | None = None):
    return client.put(
        f"/chapters/{job_id}/pages/{page_hash(i)}",
        content=page_bytes(i) if data is None else data,
    )


class TestNegotiate:
    def test_a_fresh_chapter_asks_for_every_page(self, api_client: TestClient):
        body = submission(pages=3)

        r = api_client.post("/chapters", json=body)

        assert r.status_code == 202
        assert r.json()["needed_pages"] == [p["hash"] for p in body["pages"]]

    def test_it_waits_for_pages_rather_than_for_a_worker(
        self, api_client: TestClient
    ):
        """`downloading` means "the pages are being assembled".

        It must not report `queued`: it is not in the queue, and saying
        so would both mislead the status card and hide it from the sweep
        that drops uploads nobody finishes.
        """
        r = api_client.post("/chapters", json=submission())

        assert r.json()["status"]["state"] == "downloading"
        assert api_client.app.state.queue.depth() == 0

    def test_the_chapter_labels_itself_on_the_job(self, api_client: TestClient):
        r = api_client.post("/chapters", json=submission(chapter="7"))

        assert r.json()["status"]["chapter"] == {
            "series": "Test Series",
            "chapter": "7",
            "title": None,
            "filename": None,
        }

    def test_the_page_list_is_persisted_before_bytes_are_invited(
        self, api_client: TestClient
    ):
        """Nothing else in storage records page order: uploads are keyed
        by content hash, which is orderless."""
        body = submission(pages=3)
        job_id = job_id_of(body)

        api_client.post("/chapters", json=body)

        stored = json.loads(
            api_client.app.state.registry.storage.get_bytes(
                keys.pages_manifest_key(job_id)
            )
        )
        assert [p["name"] for p in stored["pages"]] == ["000.png", "001.png", "002.png"]
        # No needed list: it would go stale the moment another job fills
        # the cache, so the worker probes per page instead.
        assert "needed" not in stored

    def test_a_path_shaped_name_is_rejected_at_submit(
        self, api_client: TestClient
    ):
        """The worker enforces this too, but there it reads as a server
        fault (`internal`) minutes later. A client bug deserves a 422
        now."""
        body = submission(pages=2)
        body["pages"][0]["name"] = "../escape.png"

        r = api_client.post("/chapters", json=body)

        assert r.status_code == 422
        assert r.json()["detail"]["code"] == "invalid_page_names"
        assert "../escape.png" in r.json()["detail"]["message"]

    def test_stem_collisions_are_rejected_at_submit(
        self, api_client: TestClient
    ):
        """001.jpg and 001.png are distinct names that collide on one
        prediction file."""
        body = submission(pages=2)
        body["pages"][0]["name"] = "001.jpg"
        body["pages"][1]["name"] = "001.png"

        r = api_client.post("/chapters", json=body)

        assert r.status_code == 422
        assert r.json()["detail"]["code"] == "invalid_page_names"

    def test_a_malformed_hash_is_rejected(self, api_client: TestClient):
        """The hash is a storage key, so its shape is not negotiable."""
        body = submission(pages=1)
        body["pages"][0]["hash"] = "../../etc/passwd"

        assert api_client.post("/chapters", json=body).status_code == 422

    def test_an_uppercase_hash_is_rejected(self, api_client: TestClient):
        """Case would fork the cache: two keys, one page."""
        body = submission(pages=1)
        body["pages"][0]["hash"] = page_hash(0).upper()

        assert api_client.post("/chapters", json=body).status_code == 422

    def test_a_chapter_with_no_pages_is_rejected(self, api_client: TestClient):
        body = submission(pages=1)
        body["pages"] = []

        assert api_client.post("/chapters", json=body).status_code == 422

    def test_too_many_pages_is_rejected(self, api_client: TestClient):
        settings = api_client.app.state.settings
        body = submission(pages=1)
        body["pages"] = [
            {"hash": f"{i:064x}", "name": f"{i}.png", "width": 1, "height": 1}
            for i in range(settings.max_pages_per_chapter + 1)
        ]

        r = api_client.post("/chapters", json=body)

        assert r.status_code == 422
        assert r.json()["detail"]["code"] == "too_many_pages"

    def test_a_full_queue_refuses_new_work(self, api_client: TestClient):
        settings = api_client.app.state.settings
        queue = api_client.app.state.queue
        for i in range(settings.max_queue_depth):
            api_client.portal.call(partial(queue.put, QueuedJob(job_id=f"filler-{i}")))

        r = api_client.post("/chapters", json=submission())

        assert r.status_code == 503
        assert r.json()["detail"]["code"] == "queue_full"

    def test_continuations_do_not_count_towards_the_queue_bound(
        self, api_client: TestClient
    ):
        """Otherwise chapters people are reading reject the next one."""
        settings = api_client.app.state.settings
        queue = api_client.app.state.queue
        for i in range(settings.max_queue_depth + 5):
            api_client.portal.call(
                partial(queue.put_continuation, QueuedJob(job_id=f"c{i}", resume=True))
            )

        assert api_client.post("/chapters", json=submission()).status_code == 202

    def test_a_client_that_submits_too_often_is_throttled(
        self, api_client: TestClient
    ):
        api_client.app.state.submit_limiter = RateLimiter(
            capacity=1, per_seconds=3600
        )

        assert api_client.post("/chapters", json=submission(chapter="1")).status_code == 202
        r = api_client.post("/chapters", json=submission(chapter="2"))

        assert r.status_code == 429
        assert r.json()["detail"]["code"] == "rate_limited"
        assert r.headers["Retry-After"]

    def test_a_throttled_submission_creates_nothing(self, api_client: TestClient):
        """A rejection must leave no status.json for a job that never ran."""
        api_client.app.state.submit_limiter = RateLimiter(
            capacity=1, per_seconds=3600
        )
        api_client.post("/chapters", json=submission(chapter="1"))
        body = submission(pages=2, chapter="2")

        assert api_client.post("/chapters", json=body).status_code == 429
        assert job_id_of(body) not in api_client.app.state.registry


class TestIdentityAndDedupe:
    def test_the_same_pages_are_the_same_job(self, api_client: TestClient):
        body = submission(pages=3)

        first = api_client.post("/chapters", json=body)
        second = api_client.post("/chapters", json=body)

        assert first.json()["status"]["job_id"] == second.json()["status"]["job_id"]
        assert second.status_code == 200  # joined, not created

    def test_a_rejoining_client_is_told_what_is_still_outstanding(
        self, api_client: TestClient
    ):
        """A reopened tab finishes an upload rather than restarting it."""
        body = submission(pages=3)
        job_id = job_id_of(body)
        api_client.post("/chapters", json=body)
        upload(api_client, job_id, 0)

        r = api_client.post("/chapters", json=body)

        assert r.json()["needed_pages"] == [page_hash(1), page_hash(2)]

    def test_a_different_page_order_is_a_different_chapter(
        self, api_client: TestClient
    ):
        """Page order is part of what the id names (§4.9)."""
        body = submission(pages=3)
        reversed_body = {**body, "pages": list(reversed(body["pages"]))}

        first = api_client.post("/chapters", json=body).json()["status"]["job_id"]
        second = api_client.post("/chapters", json=reversed_body).json()["status"][
            "job_id"
        ]

        assert first != second

    def test_metadata_does_not_change_identity(self, api_client: TestClient):
        """Only content does. Two people naming a chapter differently
        must still collapse onto one detection run."""
        body = submission(pages=2)
        renamed = {**body, "chapter": {"series": "Other Name", "chapter": "99"}}

        first = api_client.post("/chapters", json=body).json()["status"]["job_id"]
        second = api_client.post("/chapters", json=renamed).json()["status"]["job_id"]

        assert first == second


class TestNeededPages:
    """What the cache already answers, nobody has to upload again."""

    def _cache_prediction(self, client: TestClient, i: int) -> None:
        settings = client.app.state.settings
        client.app.state.registry.storage.put_bytes(
            keys.pred_cache_key(
                settings.detector, settings.model_revision, page_hash(i)
            ),
            b'{"boxes": []}',
            "application/json",
        )

    def test_a_cached_page_is_not_requested(self, api_client: TestClient):
        self._cache_prediction(api_client, 1)

        r = api_client.post("/chapters", json=submission(pages=3))

        assert r.json()["needed_pages"] == [page_hash(0), page_hash(2)]

    def test_a_fully_cached_chapter_queues_immediately(
        self, api_client: TestClient
    ):
        """Nothing to upload means nothing to wait for."""
        for i in range(3):
            self._cache_prediction(api_client, i)

        r = api_client.post("/chapters", json=submission(pages=3))

        assert r.status_code == 202
        assert r.json()["needed_pages"] == []
        assert r.json()["status"]["state"] == "queued"
        assert api_client.app.state.queue.fresh_depth() == 1

    def test_a_repeated_page_is_only_asked_for_once(self, api_client: TestClient):
        """A chapter may legitimately repeat a page, e.g. a divider."""
        body = submission(pages=1)
        body["pages"].append({**body["pages"][0], "name": "dup.png"})

        r = api_client.post("/chapters", json=body)

        assert r.json()["needed_pages"] == [page_hash(0)]

    def test_the_cache_is_namespaced_by_model(self, api_client: TestClient):
        """A prediction from another detector is not an answer to this one."""
        api_client.app.state.registry.storage.put_bytes(
            keys.pred_cache_key("some_other_model", "v9", page_hash(0)),
            b"{}",
            "application/json",
        )

        r = api_client.post("/chapters", json=submission(pages=1))

        assert r.json()["needed_pages"] == [page_hash(0)]


class TestUpload:
    def test_a_page_is_stored_under_its_hash(self, api_client: TestClient):
        body = submission(pages=2)
        job_id = job_id_of(body)
        api_client.post("/chapters", json=body)

        r = upload(api_client, job_id, 0)

        assert r.status_code == 200
        stored = api_client.app.state.registry.storage.get_bytes(
            keys.upload_key(job_id, page_hash(0))
        )
        assert stored == page_bytes(0)

    def test_bytes_that_do_not_match_the_hash_are_refused(
        self, api_client: TestClient
    ):
        """The cache-poisoning defence. Predictions are shared between
        users by page hash, so bytes stored under a hash they do not
        have would answer somebody else's page with this one."""
        body = submission(pages=2)
        job_id = job_id_of(body)
        api_client.post("/chapters", json=body)

        r = upload(api_client, job_id, 0, data=b"\x89PNG\r\n\x1a\nnot that page")

        assert r.status_code == 400
        assert r.json()["detail"]["code"] == "hash_mismatch"

    def test_a_rejected_page_leaves_nothing_stored(self, api_client: TestClient):
        body = submission(pages=2)
        job_id = job_id_of(body)
        api_client.post("/chapters", json=body)

        upload(api_client, job_id, 0, data=b"wrong")

        assert not api_client.app.state.registry.storage.exists(
            keys.upload_key(job_id, page_hash(0))
        )

    def test_an_unknown_job_is_404(self, api_client: TestClient):
        assert upload(api_client, "no-such-job", 0).status_code == 404

    def test_a_page_this_chapter_does_not_have_is_404(
        self, api_client: TestClient
    ):
        body = submission(pages=2)
        job_id = job_id_of(body)
        api_client.post("/chapters", json=body)

        r = api_client.put(
            f"/chapters/{job_id}/pages/{page_hash(9)}", content=page_bytes(9)
        )

        assert r.status_code == 404

    def test_a_pre_pivot_job_cannot_be_uploaded_to(self, api_client: TestClient):
        """It has no page list: it was built from a URL, not a submission."""
        from .conftest import enqueue

        job_id = enqueue(api_client)

        assert upload(api_client, job_id, 0).status_code == 404

    def test_an_oversized_page_is_refused(self, api_client: TestClient):
        body = submission(pages=1)
        job_id = job_id_of(body)
        api_client.post("/chapters", json=body)
        api_client.app.state.settings.max_page_bytes = 32

        r = upload(api_client, job_id, 0, data=b"x" * 64)

        assert r.status_code == 413
        assert r.json()["detail"]["code"] == "request_too_large"

    def test_a_page_upload_may_exceed_the_ordinary_request_cap(
        self, api_client: TestClient
    ):
        """Every other request is capped far lower; this one is bulk by
        nature, and must not inherit the small cap."""
        settings = api_client.app.state.settings
        data = b"\x89PNG\r\n\x1a\n" + b"x" * settings.max_request_bytes
        digest = hashlib.sha256(data).hexdigest()
        body = submission(pages=1)
        body["pages"][0]["hash"] = digest
        job_id = job_id_of(body)
        api_client.post("/chapters", json=body)

        r = api_client.put(f"/chapters/{job_id}/pages/{digest}", content=data)

        assert r.status_code == 200

    def test_the_content_type_comes_from_the_bytes(self, api_client: TestClient):
        """Not from what the client declared: the object is served back."""
        from svr_api.routes.chapters import _image_type

        assert _image_type(b"\xff\xd8\xff\xe0rest") == "image/jpeg"
        assert _image_type(b"\x89PNG\r\n\x1a\nrest") == "image/png"
        assert _image_type(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == "image/webp"
        assert _image_type(b"<html>") == "application/octet-stream"


class TestCompletion:
    def test_the_last_page_queues_the_chapter(self, api_client: TestClient):
        body = submission(pages=2)
        job_id = job_id_of(body)
        api_client.post("/chapters", json=body)

        upload(api_client, job_id, 0)
        assert api_client.app.state.queue.fresh_depth() == 0
        r = upload(api_client, job_id, 1)

        assert r.json()["state"] == "queued"
        assert api_client.app.state.queue.fresh_depth() == 1

    def test_a_queued_chapter_stops_accepting_pages(self, api_client: TestClient):
        body = submission(pages=1)
        job_id = job_id_of(body)
        api_client.post("/chapters", json=body)
        upload(api_client, job_id, 0)

        r = upload(api_client, job_id, 0)

        assert r.status_code == 409
        assert r.json()["detail"]["code"] == "not_accepting_pages"
        assert api_client.app.state.queue.fresh_depth() == 1  # not queued twice

    def test_re_sending_a_page_that_already_landed_is_a_no_op(
        self, api_client: TestClient
    ):
        """A client that never saw its response must be safe to retry."""
        body = submission(pages=2)
        job_id = job_id_of(body)
        api_client.post("/chapters", json=body)

        assert upload(api_client, job_id, 0).status_code == 200
        assert upload(api_client, job_id, 0).status_code == 200
        assert api_client.app.state.queue.fresh_depth() == 0  # still owes page 1

    async def test_only_one_of_several_racing_uploads_may_queue(
        self, tmp_path
    ):
        """A browser sends several pages at once, so two handlers can
        both be one page short when they start. The check and the claim
        are one synchronous step precisely so both cannot win."""
        from svr_api.storage import LocalStorage

        registry = JobRegistry(LocalStorage(tmp_path), tick_hz=100.0)
        registry.expect_uploads("j1", [page_hash(0), page_hash(1)])

        registry.record_upload("j1", page_hash(0))
        claims = [
            registry.record_upload("j1", page_hash(1)),
            registry.record_upload("j1", page_hash(1)),
            registry.record_upload("j1", page_hash(0)),
        ]

        assert claims == [True, False, False]

    async def test_an_untracked_job_never_claims(self, tmp_path):
        from svr_api.storage import LocalStorage

        registry = JobRegistry(LocalStorage(tmp_path), tick_hz=100.0)

        assert registry.record_upload("unknown", page_hash(0)) is False


class TestPresence:
    """An uploading client is a present client (§4.16)."""

    def test_uploading_keeps_the_job_alive(self, api_client: TestClient):
        body = submission(pages=2)
        job_id = job_id_of(body)
        api_client.post("/chapters", json=body)
        registry: JobRegistry = api_client.app.state.registry
        registry._last_interest[job_id] = 0.0

        upload(api_client, job_id, 0)

        assert registry.is_abandoned(job_id, 45) is False

    def test_a_client_that_stops_uploading_is_dropped(
        self, api_client: TestClient
    ):
        body = submission(pages=2)
        job_id = job_id_of(body)
        api_client.post("/chapters", json=body)
        registry: JobRegistry = api_client.app.state.registry
        registry._last_interest[job_id] = 0.0

        assert api_client.portal.call(
            partial(registry.abandon_idle_uploads, 45)
        ) == [job_id]
        assert api_client.get(f"/jobs/{job_id}").json()["error"]["code"] == "abandoned"

    def test_a_dropped_upload_can_be_started_again(self, api_client: TestClient):
        """`abandoned` is retryable, so resubmitting rebuilds (§4.9)."""
        body = submission(pages=2)
        job_id = job_id_of(body)
        api_client.post("/chapters", json=body)
        registry: JobRegistry = api_client.app.state.registry
        registry._last_interest[job_id] = 0.0
        api_client.portal.call(partial(registry.abandon_idle_uploads, 45))

        r = api_client.post("/chapters", json=body)

        assert r.status_code == 202
        assert r.json()["status"]["state"] == "downloading"
        assert r.json()["needed_pages"] == [page_hash(0), page_hash(1)]


class TestResumeOnReturn:
    """A reader coming back to a half-panelled chapter picks it up."""

    def _dropped_mid_chapter(self, client: TestClient, body: dict) -> str:
        job_id = job_id_of(body)
        client.post("/chapters", json=body)
        upload(client, job_id, 0)
        upload(client, job_id, 1)
        # Stand in for the worker having published a detection batch.
        client.app.state.registry.storage.put_bytes(
            keys.manifest_key(job_id), b'{"pages": []}', "application/json"
        )
        # Then take it through the abandonment path, as a claim would.
        client.app.state.registry._last_interest[job_id] = 0.0
        client.get("/internal/jobs/next?wait=0.2", headers=_AUTH)
        assert client.get(f"/jobs/{job_id}").json()["error"]["code"] == "abandoned"
        return job_id

    def test_returning_resumes_rather_than_rebuilding(self, api_client: TestClient):
        body = submission(pages=2)
        job_id = self._dropped_mid_chapter(api_client, body)

        r = api_client.post("/chapters", json=body)

        assert r.status_code == 200
        assert r.json()["status"]["job_id"] == job_id  # same job, not a fresh one
        assert r.json()["status"]["state"] == "detecting"
        assert r.json()["status"]["error"] is None

    def test_it_asks_for_no_pages(self, api_client: TestClient):
        """They are already in storage; that is what resuming means."""
        body = submission(pages=2)
        self._dropped_mid_chapter(api_client, body)

        assert api_client.post("/chapters", json=body).json()["needed_pages"] == []

    def test_swept_uploads_are_recollected_not_looped(
        self, api_client: TestClient
    ):
        """If an external sweep took uploads/, blind resumption would
        fail `interrupted` on every resubmission forever. The resume
        branch re-checks what is answerable and collects the rest."""
        body = submission(pages=2)
        job_id = self._dropped_mid_chapter(api_client, body)
        api_client.app.state.registry.storage.delete_prefix(
            keys.upload_prefix(job_id)
        )

        r = api_client.post("/chapters", json=body)

        assert r.status_code == 200
        assert r.json()["status"]["state"] == "downloading"
        assert r.json()["status"]["error"] is None
        assert set(r.json()["needed_pages"]) == {p["hash"] for p in body["pages"]}

        # Completing the re-collection queues the job as usual.
        upload(api_client, job_id, 0)
        assert upload(api_client, job_id, 1).json()["state"] == "queued"

    def test_the_work_already_done_is_not_deleted(self, api_client: TestClient):
        """The whole point. `delete_prefix` is what this path avoids."""
        body = submission(pages=2)
        job_id = self._dropped_mid_chapter(api_client, body)

        api_client.post("/chapters", json=body)

        assert api_client.app.state.registry.storage.exists(keys.manifest_key(job_id))

    def test_it_comes_back_as_a_continuation(self, api_client: TestClient):
        body = submission(pages=2)
        job_id = self._dropped_mid_chapter(api_client, body)

        api_client.post("/chapters", json=body)

        r = api_client.get("/internal/jobs/next?wait=1", headers=_AUTH)
        assert r.json()["job_id"] == job_id
        assert r.json()["resume"] is True

    def test_a_fresh_chapter_still_outranks_it(self, api_client: TestClient):
        """It is already openable; someone else's chapter is not (§4.17)."""
        body = submission(pages=2)
        resumed = self._dropped_mid_chapter(api_client, body)
        api_client.post("/chapters", json=body)

        # A second chapter, cached end to end so it queues on submission.
        settings = api_client.app.state.settings
        other_hash = f"{7:064x}"
        api_client.app.state.registry.storage.put_bytes(
            keys.pred_cache_key(settings.detector, settings.model_revision, other_hash),
            b"{}",
            "application/json",
        )
        fresh = api_client.post(
            "/chapters",
            json={
                "chapter": {"series": "Other", "chapter": "1"},
                "pages": [
                    {"hash": other_hash, "name": "1.png", "width": 1, "height": 1}
                ],
            },
        ).json()["status"]["job_id"]

        first = api_client.get("/internal/jobs/next?wait=1", headers=_AUTH)
        second = api_client.get("/internal/jobs/next?wait=1", headers=_AUTH)

        assert first.json()["job_id"] == fresh
        assert second.json()["job_id"] == resumed

    def test_nothing_published_still_rebuilds(self, api_client: TestClient):
        """No manifest means no predictions, so there is nothing to resume."""
        body = submission(pages=2)
        job_id = job_id_of(body)
        api_client.post("/chapters", json=body)
        api_client.app.state.registry._last_interest[job_id] = 0.0
        api_client.portal.call(
            partial(api_client.app.state.registry.abandon_idle_uploads, 45)
        )

        r = api_client.post("/chapters", json=body)

        assert r.status_code == 202  # a fresh job, from the top
        assert r.json()["status"]["state"] == "downloading"


class TestRehydration:
    """Statuses written before the pivot must still load.

    They carry a `source_url` the model no longer declares and no
    `chapter` at all. A parse failure would not just lose the job: the
    registry treats an unreadable status.json as an absent one, so the
    job would silently rebuild and re-panel a chapter already sitting in
    storage.
    """

    def test_a_pre_pivot_status_still_loads(self, api_client: TestClient):
        from svr_api.schemas import JobStatus

        storage = api_client.app.state.registry.storage
        storage.put_bytes(
            keys.status_key("legacy1"),
            b"""{
              "job_id": "legacy1",
              "state": "ready",
              "message": "Ready!",
              "source_url": "https://example.com/manga/x/c1",
              "created_at": "2026-08-01T00:00:00Z",
              "updated_at": "2026-08-01T00:10:00Z",
              "pipeline_version": "0.0.1"
            }""",
            "application/json",
        )

        r = api_client.get("/jobs/legacy1")

        assert r.status_code == 200
        assert r.json()["chapter"] is None
        assert JobStatus.model_validate(r.json()).state is JobState.ready

    def test_a_pre_pivot_chapter_block_still_loads(self, api_client: TestClient):
        """`page_count` was a required field on ChapterMeta and is gone."""
        storage = api_client.app.state.registry.storage
        storage.put_bytes(
            keys.status_key("legacy2"),
            b"""{
              "job_id": "legacy2",
              "state": "ready",
              "message": "Ready!",
              "chapter": {"series": "S", "chapter": "1", "page_count": 42},
              "source_url": "https://example.com/manga/x/c1",
              "created_at": "2026-08-01T00:00:00Z",
              "updated_at": "2026-08-01T00:10:00Z",
              "pipeline_version": "0.0.1"
            }""",
            "application/json",
        )

        r = api_client.get("/jobs/legacy2")

        assert r.status_code == 200
        assert r.json()["chapter"]["series"] == "S"
        assert "page_count" not in r.json()["chapter"]
