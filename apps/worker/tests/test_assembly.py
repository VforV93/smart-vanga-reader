"""Assembling a chapter from what the client uploaded and what is cached.

The worker no longer fetches anything: a job arrives with its pages
already in storage — as bytes under ``uploads/{id}/``, or as somebody
else's prediction in the cross-user cache — and the first stage's whole
job is to put the right answer for each page into scratch.

What these pin is the contract that replaced the old "upload the pages
while detecting them" dance. Page images are not uploaded anywhere any
more (the client renders from its own copy), so what must hold before
``ready`` is not that every image is durable but that every *prediction*
is: in the job's own ``preds/`` and in the cache the next chapter will
find it by. The other half is who owns the uploaded bytes — deleted when
the chapter is done or refused, kept when somebody is still going to
need them.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from svr_api.jobs import keys
from svr_api.schemas import (
    ChapterMeta,
    JobState,
    JobStatus,
    PageManifest,
    PageRef,
    WorkerAction,
    WorkerDirective,
)
from svr_api.storage import LocalStorage
from svr_worker.pipeline import run_job

from svr.core.schema import Annotation, Box

DETECTOR = "magi_v2"
REVISION = "step-12000"
JOB = "job1"
META = ChapterMeta(series="Berserk", chapter="c1")


# ── doubles ──────────────────────────────────────────────────────────────


class RecordingStorage:
    """A real :class:`LocalStorage` with a log of what it was asked to do.

    Real, because assembly is mostly storage semantics — a miss has to
    raise ``KeyError``, ``delete_prefix`` has to actually remove the
    uploads — and a hand-written fake that got any of that subtly wrong
    would pass tests the deployed backend fails.
    """

    def __init__(self, root: Path) -> None:
        self._inner = LocalStorage(root)
        self.written: list[str] = []
        self.deleted: list[str] = []

    def put_bytes(self, key: str, data: bytes, content_type: str = "") -> None:
        self.written.append(key)
        self._inner.put_bytes(key, data, content_type)

    def put_file(self, key: str, path: Path, content_type: str | None = None) -> None:
        self.written.append(key)
        self._inner.put_file(key, path, content_type)

    def get_bytes(self, key: str) -> bytes:
        return self._inner.get_bytes(key)

    def download_to(self, key: str, path: Path) -> None:
        self._inner.download_to(key, path)

    def exists(self, key: str) -> bool:
        return self._inner.exists(key)

    def list_prefix(self, prefix: str):
        return self._inner.list_prefix(prefix)

    def delete_prefix(self, prefix: str) -> None:
        self.deleted.append(prefix)
        self._inner.delete_prefix(prefix)

    # — assertions the tests read —

    def has(self, key: str) -> bool:
        return self._inner.exists(key)

    def manifest(self) -> dict:
        return json.loads(self._inner.get_bytes(keys.manifest_key(JOB)))

    def error_log(self) -> str:
        return self._inner.get_bytes(keys.error_log_key(JOB)).decode()

    def uploads(self) -> list[str]:
        return list(self._inner.list_prefix(keys.upload_prefix(JOB)))


class ScriptedClient:
    """Answers ``continue`` until the nth report, then the given action."""

    def __init__(self, action: WorkerAction = "continue", *, at: int = 10**6) -> None:
        self._action = action
        self._at = at
        self.reports: list[dict] = []

    async def report(self, job_id, update, *, terminal: bool = False):
        self.reports.append(update.applied_fields())
        action = self._action if len(self.reports) >= self._at else "continue"
        now = "2026-08-27T00:00:00Z"
        return WorkerDirective(
            action=action,
            status=JobStatus(
                job_id=job_id,
                state=JobState.detecting,
                message="…",
                created_at=now,
                updated_at=now,
                pipeline_version="0.0.1",
            ),
        )

    @property
    def states(self) -> list[JobState]:
        return [r["state"] for r in self.reports if "state" in r]

    @property
    def messages(self) -> list[str]:
        return [r["message"] for r in self.reports if "message" in r]

    def error(self):
        return next(r["error"] for r in self.reports if r.get("error"))


class FakePredictor:
    _device = "cpu"

    def __init__(self) -> None:
        self.pages_seen: list[str] = []
        self.batches_run = 0

    def _ensure_loaded(self) -> None:
        pass

    def predict_pages(self, pages, *, on_progress=None):
        self.batches_run += 1
        for p in pages:
            # A page answered from the prediction cache never has its
            # image pulled, so reaching the detector at all means
            # assembly decided this page still needed predicting.
            assert p.is_file(), f"{p.name} was handed to the detector but is not on disk"
        self.pages_seen.extend(p.name for p in pages)
        return [
            Annotation(
                image=p.name,
                width=100,
                height=200,
                boxes=[Box(cls="panel", xyxy=(1.0, 1.0, 50.0, 50.0), score=0.9)],
            )
            for p in pages
        ]


# ── seeding ──────────────────────────────────────────────────────────────


def _page_bytes(name: str) -> bytes:
    return f"image-of-{name}".encode()


def _cached_prediction(image: str) -> bytes:
    """A prediction as the cache holds it: named for whoever cached it."""
    return json.dumps(
        {
            "image": image,
            "width": 100,
            "height": 200,
            "flags": [],
            "boxes": [
                {"cls": "panel", "xyxy": [2.0, 2.0, 60.0, 60.0], "score": 0.8}
            ],
        }
    ).encode()


def seed(
    storage: RecordingStorage,
    names: list[str],
    *,
    cached: tuple[str, ...] = (),
    missing: tuple[str, ...] = (),
    chapter: ChapterMeta = META,
) -> list[PageRef]:
    """Put a submitted chapter in storage, the way the API leaves one.

    ``cached`` pages have a prediction in the cross-user cache and no
    uploaded bytes — exactly what the negotiation leaves behind when it
    tells the client not to bother sending them. ``missing`` pages have
    neither, which is the client that stopped uploading half way.
    """
    refs = [
        PageRef(
            hash=hashlib.sha256(_page_bytes(n)).hexdigest(),
            name=n,
            width=100,
            height=200,
        )
        for n in names
    ]
    needed = [r.hash for r in refs if r.name not in cached]
    storage.put_bytes(
        keys.pages_manifest_key(JOB),
        PageManifest(chapter=chapter, pages=refs, needed=needed)
        .model_dump_json()
        .encode(),
        "application/json",
    )
    for ref in refs:
        if ref.name in cached:
            storage.put_bytes(
                keys.pred_cache_key(DETECTOR, REVISION, ref.hash),
                # Deliberately not this chapter's page name: the cache is
                # keyed by content and shared between chapters.
                _cached_prediction(f"someone-elses-{ref.name}"),
                "application/json",
            )
        elif ref.name not in missing:
            storage.put_bytes(
                keys.upload_key(JOB, ref.hash), _page_bytes(ref.name), "image/jpeg"
            )
    storage.written.clear()
    storage.deleted.clear()
    return refs


@pytest.fixture
def storage(tmp_path: Path) -> RecordingStorage:
    return RecordingStorage(tmp_path / "bucket")


async def _run(
    storage: RecordingStorage,
    tmp_path: Path,
    *,
    client: ScriptedClient | None = None,
    predictor: FakePredictor | None = None,
    batch_size: int = 10,
) -> tuple[ScriptedClient, FakePredictor]:
    client = client or ScriptedClient()
    predictor = predictor or FakePredictor()
    await run_job(
        job_id=JOB,
        client=client,
        storage=storage,
        predictor=predictor,
        scratch_root=tmp_path / "scratch",
        batch_size=batch_size,
        detector=DETECTOR,
        revision=REVISION,
    )
    return client, predictor


# ── tests ────────────────────────────────────────────────────────────────


class TestFreshChapter:
    async def test_it_assembles_detects_and_publishes(
        self, storage: RecordingStorage, tmp_path: Path
    ):
        seed(storage, ["001.jpg", "002.jpg", "003.jpg"])

        client, predictor = await _run(storage, tmp_path)

        assert client.states[-1] is JobState.ready
        assert predictor.pages_seen == ["001.jpg", "002.jpg", "003.jpg"]
        manifest = storage.manifest()
        assert manifest["complete"] is True
        assert [p["image"] for p in manifest["pages"]] == [
            "001.jpg",
            "002.jpg",
            "003.jpg",
        ]

    async def test_the_page_order_is_the_submitted_one(
        self, storage: RecordingStorage, tmp_path: Path
    ):
        """Not sorted: the client already ordered the archive it unpacked,
        and a chapter whose pages are named out of alphabetical order is
        a chapter, not a bug."""
        seed(storage, ["cover.jpg", "002.jpg", "001.jpg"])

        _, predictor = await _run(storage, tmp_path)

        assert predictor.pages_seen == ["cover.jpg", "002.jpg", "001.jpg"]
        assert [p["image"] for p in storage.manifest()["pages"]] == [
            "cover.jpg",
            "002.jpg",
            "001.jpg",
        ]

    async def test_the_chapter_is_labelled_from_the_submission(
        self, storage: RecordingStorage, tmp_path: Path
    ):
        seed(storage, ["001.jpg"], chapter=ChapterMeta(series="Vinland Saga", chapter="12"))

        await _run(storage, tmp_path)

        assert storage.manifest()["chapter"] == "Vinland Saga 12"

    async def test_the_worker_never_reports_downloading(
        self, storage: RecordingStorage, tmp_path: Path
    ):
        """Downloading is the client's phase now, and it is over by the
        time a job is queued. A worker announcing it would walk the
        status card backwards into a phase nobody is in."""
        seed(storage, ["001.jpg"])

        client, _ = await _run(storage, tmp_path)

        assert client.states == [JobState.detecting, JobState.ready]

    async def test_no_page_images_are_uploaded(
        self, storage: RecordingStorage, tmp_path: Path
    ):
        """The reader renders from the client's own copy, so pushing the
        images back up would be bytes nobody ever fetches (§4.8)."""
        seed(storage, ["001.jpg", "002.jpg"])

        await _run(storage, tmp_path)

        assert not [k for k in storage.written if k.startswith(keys.pages_prefix(JOB))]

    async def test_scratch_is_cleaned_up(
        self, storage: RecordingStorage, tmp_path: Path
    ):
        seed(storage, ["001.jpg"])

        await _run(storage, tmp_path)

        assert not (tmp_path / "scratch" / JOB).exists()


class TestPredictionCache:
    async def test_a_cached_page_is_never_detected(
        self, storage: RecordingStorage, tmp_path: Path
    ):
        seed(storage, ["001.jpg", "002.jpg", "003.jpg"], cached=("002.jpg",))

        _, predictor = await _run(storage, tmp_path)

        assert predictor.pages_seen == ["001.jpg", "003.jpg"]

    async def test_a_cached_page_still_lands_in_the_manifest(
        self, storage: RecordingStorage, tmp_path: Path
    ):
        """Under *this* chapter's page name — the cached copy carries
        whoever cached it, and the manifest is keyed by name."""
        seed(storage, ["001.jpg", "002.jpg"], cached=("002.jpg",))

        await _run(storage, tmp_path)

        pages = {p["image"]: p for p in storage.manifest()["pages"]}
        assert set(pages) == {"001.jpg", "002.jpg"}
        assert not pages["002.jpg"].get("pending")
        # The cached prediction's own box, not one this run produced.
        assert pages["002.jpg"]["panels"][0]["xyxy"] == [2.0, 2.0, 60.0, 60.0]

    async def test_a_fully_cached_chapter_runs_the_detector_at_all(
        self, storage: RecordingStorage, tmp_path: Path
    ):
        """The negotiation queues it immediately with nothing to upload,
        so the manifest has to be published by a run that detects
        nothing — a `ready` job without one is discarded as stale."""
        seed(storage, ["001.jpg", "002.jpg"], cached=("001.jpg", "002.jpg"))

        client, predictor = await _run(storage, tmp_path)

        assert predictor.batches_run == 0
        assert client.states[-1] is JobState.ready
        assert storage.manifest()["complete"] is True

    async def test_new_predictions_are_mirrored_to_the_cache(
        self, storage: RecordingStorage, tmp_path: Path
    ):
        refs = seed(storage, ["001.jpg", "002.jpg"])

        await _run(storage, tmp_path)

        for ref in refs:
            assert storage.has(keys.pred_cache_key(DETECTOR, REVISION, ref.hash))

    async def test_the_job_keeps_its_own_copy_of_what_it_predicted(
        self, storage: RecordingStorage, tmp_path: Path
    ):
        """`jobs/{id}/preds/` stays, for debugging (§4.8)."""
        seed(storage, ["001.jpg"])

        await _run(storage, tmp_path)

        assert storage.has(keys.pred_key(JOB, "001.json"))

    async def test_cached_pages_are_not_copied_into_the_jobs_preds(
        self, storage: RecordingStorage, tmp_path: Path
    ):
        """That copy records what this run detected. A page it did not
        detect is one round-trip of duplication for nothing."""
        seed(storage, ["001.jpg", "002.jpg"], cached=("002.jpg",))

        await _run(storage, tmp_path)

        assert storage.has(keys.pred_key(JOB, "001.json"))
        assert not storage.has(keys.pred_key(JOB, "002.json"))

    async def test_leading_cached_batches_count_as_done(
        self, storage: RecordingStorage, tmp_path: Path
    ):
        """The prefix invariant has to survive cache hits: a batch fully
        answered by the cache must pass the same "already done" test a
        batch this worker detected would."""
        seed(
            storage,
            ["001.jpg", "002.jpg", "003.jpg", "004.jpg"],
            cached=("001.jpg", "002.jpg"),
        )

        client, predictor = await _run(storage, tmp_path, batch_size=2)

        assert predictor.pages_seen == ["003.jpg", "004.jpg"]
        # And the reader is told it starts at batch 1 of 2, not 0 of 2.
        batches = [r["batches"] for r in client.reports if r.get("batches")]
        assert [(b.current, b.total) for b in batches] == [(1, 2), (2, 2)]

    async def test_a_batch_answered_only_in_part_detects_the_rest(
        self, storage: RecordingStorage, tmp_path: Path
    ):
        seed(
            storage,
            ["001.jpg", "002.jpg", "003.jpg", "004.jpg"],
            cached=("003.jpg",),
        )

        _, predictor = await _run(storage, tmp_path, batch_size=2)

        assert predictor.pages_seen == ["001.jpg", "002.jpg", "004.jpg"]
        assert storage.manifest()["complete"] is True


class TestMissingPages:
    async def test_a_page_with_neither_answer_fails_interrupted(
        self, storage: RecordingStorage, tmp_path: Path
    ):
        seed(storage, ["001.jpg", "002.jpg"], missing=("002.jpg",))

        client, predictor = await _run(storage, tmp_path)

        assert client.states[-1] is JobState.failed
        assert client.error().code == "interrupted"
        assert predictor.batches_run == 0

    async def test_the_uploads_that_did_arrive_are_kept(
        self, storage: RecordingStorage, tmp_path: Path
    ):
        """`interrupted` is retryable, and the re-submission's
        needed_pages skips whatever bytes are still there — deleting
        them would make the client send the whole chapter again."""
        seed(storage, ["001.jpg", "002.jpg"], missing=("002.jpg",))

        await _run(storage, tmp_path)

        assert len(storage.uploads()) == 1
        assert storage.deleted == []

    async def test_the_traceback_names_the_page(
        self, storage: RecordingStorage, tmp_path: Path
    ):
        seed(storage, ["001.jpg", "002.jpg"], missing=("002.jpg",))

        await _run(storage, tmp_path)

        assert "002.jpg" in storage.error_log()


class TestUploadLifecycle:
    async def test_ready_deletes_them(
        self, storage: RecordingStorage, tmp_path: Path
    ):
        seed(storage, ["001.jpg", "002.jpg"])

        await _run(storage, tmp_path)

        assert storage.uploads() == []
        assert storage.deleted == [keys.upload_prefix(JOB)]

    async def test_a_hand_off_keeps_them(
        self, storage: RecordingStorage, tmp_path: Path
    ):
        """The continuation has pages this run never reached, and they
        exist nowhere else."""
        seed(storage, ["001.jpg", "002.jpg", "003.jpg", "004.jpg"])
        # Reports: 1 assembly, 2 phase start, 3 batch 1 done.
        client = ScriptedClient("hand_off", at=3)

        client, predictor = await _run(
            storage, tmp_path, client=client, batch_size=2
        )

        assert predictor.batches_run == 1
        assert JobState.ready not in client.states
        assert len(storage.uploads()) == 4
        assert storage.deleted == []

    async def test_being_dropped_keeps_them(
        self, storage: RecordingStorage, tmp_path: Path
    ):
        """`abandoned` is retryable too: a reader who comes back
        re-enters through the same submission."""
        seed(storage, ["001.jpg", "002.jpg"])

        client, predictor = await _run(
            storage, tmp_path, client=ScriptedClient("stop", at=1)
        )

        # Checked on the way *into* assembly: no point pulling a
        # chapter's pages down to find out afterwards nobody wants them.
        assert predictor.batches_run == 0
        assert client.states == []
        assert len(storage.uploads()) == 2

    async def test_an_internal_failure_drops_them(
        self, storage: RecordingStorage, tmp_path: Path
    ):
        """A verdict: this job will never be re-run, so its bytes are
        dead weight."""
        seed(storage, ["001.jpg"])

        class BrokenPredictor(FakePredictor):
            def predict_pages(self, pages, *, on_progress=None):
                raise RuntimeError("the model fell over")

        client, _ = await _run(storage, tmp_path, predictor=BrokenPredictor())

        assert client.error().code == "internal"
        assert storage.uploads() == []


class TestResume:
    async def test_a_continuation_reassembles_and_finishes(
        self, storage: RecordingStorage, tmp_path: Path
    ):
        """The second run may be a different worker with an empty disk,
        so everything it needs has to have been durable: the earlier
        batches' predictions in the cache, the untouched pages in
        uploads."""
        seed(storage, ["001.jpg", "002.jpg", "003.jpg", "004.jpg"])
        await _run(
            storage,
            tmp_path,
            client=ScriptedClient("hand_off", at=3),
            batch_size=2,
        )

        client, predictor = await _run(
            storage, tmp_path / "second-worker", batch_size=2
        )

        assert predictor.pages_seen == ["003.jpg", "004.jpg"]  # batch 1 not redone
        assert client.states[-1] is JobState.ready
        manifest = storage.manifest()
        assert manifest["complete"] is True
        assert len(manifest["pages"]) == 4

    async def test_the_batch_counter_does_not_walk_backwards(
        self, storage: RecordingStorage, tmp_path: Path
    ):
        seed(storage, ["001.jpg", "002.jpg", "003.jpg", "004.jpg"])
        await _run(
            storage,
            tmp_path,
            client=ScriptedClient("hand_off", at=3),
            batch_size=2,
        )

        client, _ = await _run(storage, tmp_path / "second-worker", batch_size=2)

        batches = [r["batches"] for r in client.reports if r.get("batches")]
        assert [(b.current, b.total) for b in batches] == [(1, 2), (2, 2)]

    async def test_it_says_so(self, storage: RecordingStorage, tmp_path: Path):
        seed(storage, ["001.jpg"])

        client, _ = await _run(storage, tmp_path)
        resumed = ScriptedClient()
        await run_job(
            job_id=JOB,
            client=resumed,
            storage=storage,
            predictor=FakePredictor(),
            scratch_root=tmp_path / "again",
            batch_size=10,
            detector=DETECTOR,
            revision=REVISION,
            resume=True,
        )

        assert client.messages[0].startswith("Assembling")
        assert resumed.messages[0] == "Picking the chapter back up…"


class TestLegacyChapters:
    """Pre-pivot jobs have no page list; their images are under jobs/."""

    async def test_one_is_restored_from_its_stored_pages(
        self, storage: RecordingStorage, tmp_path: Path
    ):
        from PIL import Image

        # Real images: the old restore has no page list to read
        # dimensions from, so it reads them off the files.
        src = tmp_path / "legacy"
        src.mkdir()
        for name in ("001.png", "002.png"):
            Image.new("RGB", (300, 400), "white").save(src / name)
            storage.put_file(keys.page_key(JOB, name), src / name)
        storage.written.clear()

        client, predictor = await _run(storage, tmp_path, batch_size=1)

        assert predictor.pages_seen == ["001.png", "002.png"]
        assert client.states[-1] is JobState.ready
        assert storage.manifest()["complete"] is True

    async def test_its_predictions_are_not_filed_in_the_shared_cache(
        self, storage: RecordingStorage, tmp_path: Path
    ):
        """The cache is keyed by page content hash and nothing ever
        hashed these pages."""
        from PIL import Image

        src = tmp_path / "legacy"
        src.mkdir()
        Image.new("RGB", (300, 400), "white").save(src / "001.png")
        storage.put_file(keys.page_key(JOB, "001.png"), src / "001.png")
        storage.written.clear()

        await _run(storage, tmp_path)

        assert not [k for k in storage.written if k.startswith(keys.PRED_CACHE_ROOT)]
        assert storage.has(keys.pred_key(JOB, "001.json"))

    async def test_a_job_with_neither_fails_retryably(
        self, storage: RecordingStorage, tmp_path: Path
    ):
        """Nothing to run and nothing to blame the chapter for — the
        same landing as a fresh job whose uploads were swept."""
        client, _ = await _run(storage, tmp_path)

        assert client.error().code == "interrupted"


class TestUnusablePageNames:
    """A name is a filename, a prediction's stem and a manifest key."""

    async def test_two_pages_sharing_a_stem_are_refused(
        self, storage: RecordingStorage, tmp_path: Path
    ):
        """`001.jpg` and `001.png` are one prediction file, so one of the
        two would stay pending for the life of the chapter."""
        seed(storage, ["001.jpg", "001.png"])

        client, predictor = await _run(storage, tmp_path)

        assert client.error().code == "internal"
        assert predictor.batches_run == 0
        assert "must be distinct" in storage.error_log()

    async def test_a_name_that_is_a_path_is_refused(
        self, storage: RecordingStorage, tmp_path: Path
    ):
        seed(storage, ["../../etc/passwd"])

        client, _ = await _run(storage, tmp_path)

        assert client.error().code == "internal"
        assert "not a plain filename" in storage.error_log()
        assert not (tmp_path / "etc").exists()
