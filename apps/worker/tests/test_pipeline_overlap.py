"""Uploading pages must not gate the start of detection.

Detection reads pages from local scratch, so pushing them to storage is
work that can happen alongside it. What must still hold is the promise
``ready`` makes: by the time a client is told to read, every page is
durable. These tests pin both halves — the overlap, and the barrier
before ``ready`` — because the two are easy to break in opposite
directions.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
from PIL import Image
from svr_api.schemas import JobState
from svr_worker import pipeline
from svr_worker.pipeline import _upload_dir, run_job

from svr.core.schema import Annotation, Box
from svr.download import base as source

_URL = "https://mangaplus.shueisha.co.jp/viewer/1000486"
_PAGES = 3


class RecordingClient:
    def __init__(self) -> None:
        self.reports: list[dict] = []
        self.terminal: list[dict] = []

    async def report(self, job_id, update, *, terminal: bool = False) -> None:
        fields = update.applied_fields()
        self.reports.append(fields)
        if terminal:
            self.terminal.append(fields)

    @property
    def states(self) -> list[JobState]:
        return [r["state"] for r in self.reports if "state" in r]


class TracingStorage:
    """Records what was written, and can rendezvous with the detector.

    With ``rendezvous`` set, a page upload announces itself and then
    waits for detection to announce itself. The predictor does the
    mirror image. Both sides can only get past their wait if the two are
    genuinely running at the same time — so serialising them in *either*
    direction trips the timeout instead of quietly passing.
    """

    def __init__(self, *, rendezvous: bool = False) -> None:
        self.written: list[str] = []
        self.rendezvous = rendezvous
        self.page_started = threading.Event()
        self.detect_started = threading.Event()
        self.timed_out = False
        self._lock = threading.Lock()

    def put_file(self, key, path, content_type=None) -> None:
        if self.rendezvous and "/pages/" in key:
            self.page_started.set()
            if not self.detect_started.wait(timeout=10):
                self.timed_out = True
        with self._lock:
            self.written.append(key)

    def put_bytes(self, key, data, content_type) -> None:
        with self._lock:
            self.written.append(key)

    def get_bytes(self, key) -> bytes:
        # No catalog in these tests: every chapter takes the download
        # path, so a catalog lookup is always a miss.
        raise KeyError(key)


class SlowPageStorage(TracingStorage):
    """Page uploads that take observable time.

    Against instant uploads the pages happen to land during the download
    stage, so a manifest published without waiting for them still comes
    out last and an ordering assertion passes by luck. The delay is what
    makes the barrier the *reason* the ordering holds.
    """

    def put_file(self, key, path, content_type=None) -> None:
        if "/pages/" in key:
            time.sleep(0.2)
        super().put_file(key, path, content_type)


class SignallingPredictor:
    """Stands in for the detector; can rendezvous with a page upload."""

    _device = "cpu"

    def __init__(self, storage: TracingStorage) -> None:
        self._storage = storage

    def _ensure_loaded(self) -> None:
        pass

    def predict_pages(self, pages, *, on_progress=None):
        if self._storage.rendezvous:
            self._storage.detect_started.set()
            if not self._storage.page_started.wait(timeout=10):
                self._storage.timed_out = True
        return [
            Annotation(
                image=p.name,
                width=100,
                height=200,
                boxes=[Box(cls="panel", xyxy=(1.0, 1.0, 50.0, 50.0), score=0.9)],
            )
            for p in pages
        ]


@pytest.fixture
def fake_download(monkeypatch):
    """Write pages to scratch without touching the network."""

    def _download(source_url, pages_dir, *, concurrency=6, on_progress=None, **kw):
        pages_dir.mkdir(parents=True, exist_ok=True)
        for i in range(1, _PAGES + 1):
            # Real images, not stub bytes: building a manifest reads each
            # page's dimensions from its header, and a pending page is
            # one the detector hasn't reached yet — so a file PIL cannot
            # open would fail the job on any batch size below _PAGES.
            Image.new("RGB", (100, 200), "white").save(pages_dir / f"{i:03d}.jpg")
        return source.ChapterMeta(
            series="x", chapter="1", title="t", page_count=_PAGES
        )

    monkeypatch.setattr(pipeline.mangaplus, "download_chapter", _download)


async def _run(
    client, storage, predictor, tmp_path: Path, *, batch_size: int = _PAGES
) -> None:
    await run_job(
        job_id="job1",
        source_url=_URL,
        client=client,
        storage=storage,
        predictor=predictor,
        scratch_root=tmp_path,
        batch_size=batch_size,
    )


class TestUploadOverlap:
    async def test_detection_runs_while_pages_upload(
        self, fake_download, tmp_path: Path
    ):
        storage = TracingStorage(rendezvous=True)
        client = RecordingClient()
        predictor = SignallingPredictor(storage)

        await _run(client, storage, predictor, tmp_path)

        # Only reachable if the upload and the detector were in flight
        # together. Awaiting the upload before detecting — the old
        # behaviour — leaves each side waiting on the other.
        assert not storage.timed_out, "the upload and the detector did not overlap"
        assert client.states[-1] is JobState.ready

    async def test_ready_waits_for_every_page(self, fake_download, tmp_path: Path):
        storage = TracingStorage()
        client = RecordingClient()
        predictor = SignallingPredictor(storage)

        await _run(client, storage, predictor, tmp_path)

        assert client.states[-1] is JobState.ready
        # The promise ready makes: all pages durable before anyone reads.
        pages = [k for k in storage.written if "/pages/" in k]
        assert len(pages) == _PAGES

    async def test_a_failed_page_upload_fails_the_job(
        self, fake_download, tmp_path: Path
    ):
        class BrokenStorage(TracingStorage):
            def put_file(self, key, path, content_type=None) -> None:
                if "/pages/" in key:
                    raise OSError("spaces is down")
                super().put_file(key, path, content_type)

        storage = BrokenStorage()
        client = RecordingClient()
        predictor = SignallingPredictor(storage)

        await _run(client, storage, predictor, tmp_path)

        # Moving the upload off the critical path must not let a failed
        # upload be reported as a readable chapter.
        assert client.states[-1] is JobState.failed
        assert JobState.ready not in client.states

    async def test_pages_are_durable_before_the_first_manifest(
        self, fake_download, tmp_path: Path
    ):
        """The barrier is the first manifest, not ``ready``.

        Publishing a manifest is what makes a chapter openable, and the
        manifest endpoint stopped gating on ``ready`` when detection
        became batched. So a reader can be looking at page images while
        the job is still ``detecting`` — if the upload were still only
        awaited before ``ready``, those requests would 404.
        """
        storage = SlowPageStorage()
        client = RecordingClient()
        predictor = SignallingPredictor(storage)

        # One page per batch, so the first manifest goes up as early as
        # it ever could — the worst case for this ordering.
        await _run(client, storage, predictor, tmp_path, batch_size=1)

        first_manifest = next(
            i for i, k in enumerate(storage.written) if k.endswith("manifest.json")
        )
        page_writes = [i for i, k in enumerate(storage.written) if "/pages/" in k]
        assert len(page_writes) == _PAGES
        assert max(page_writes) < first_manifest, (
            "a manifest was published while page images were still uploading"
        )

    async def test_scratch_is_cleaned_up(self, fake_download, tmp_path: Path):
        storage = TracingStorage()
        client = RecordingClient()
        predictor = SignallingPredictor(storage)

        await _run(client, storage, predictor, tmp_path)

        assert not (tmp_path / "job1").exists()


class TestUploadDir:
    def test_uploads_every_file(self, tmp_path: Path):
        for i in range(5):
            (tmp_path / f"{i}.jpg").write_bytes(b"x")
        storage = TracingStorage()

        _upload_dir(storage, tmp_path, "jobs/j/pages/")

        assert sorted(storage.written) == [f"jobs/j/pages/{i}.jpg" for i in range(5)]

    def test_uploads_run_concurrently(self, tmp_path: Path):
        for i in range(8):
            (tmp_path / f"{i}.jpg").write_bytes(b"x")

        live = 0
        peak = 0
        lock = threading.Lock()
        barrier = threading.Event()

        class CountingStorage:
            def put_file(self, key, path, content_type=None) -> None:
                nonlocal live, peak
                with lock:
                    live += 1
                    peak = max(peak, live)
                barrier.wait(timeout=0.5)
                with lock:
                    live -= 1

        _upload_dir(CountingStorage(), tmp_path, "jobs/j/pages/")

        assert peak > 1

    def test_an_empty_dir_is_not_an_error(self, tmp_path: Path):
        storage = TracingStorage()
        _upload_dir(storage, tmp_path, "jobs/j/pages/")
        assert storage.written == []

    def test_a_failure_propagates(self, tmp_path: Path):
        (tmp_path / "a.jpg").write_bytes(b"x")

        class BrokenStorage:
            def put_file(self, key, path, content_type=None) -> None:
                raise OSError("spaces is down")

        with pytest.raises(OSError, match="spaces is down"):
            _upload_dir(BrokenStorage(), tmp_path, "jobs/j/pages/")


class TestCatalogFastPath:
    """A catalogued chapter is unzipped from storage, not downloaded."""

    async def test_catalog_hit_skips_the_source(self, monkeypatch, tmp_path: Path):
        from svr_api import catalog

        # Seed a catalog zip for the chapter this job's URL points at.
        chapter_id = source_module_chapter_id()
        pages_src = tmp_path / "src"
        pages_src.mkdir()
        for i in range(1, _PAGES + 1):
            Image.new("RGB", (100, 200), "white").save(pages_src / f"{i:03d}.jpg")
        storage = LocalCatalogStorage(tmp_path / "store")
        catalog.store_chapter(
            storage, chapter_id, pages_src,
            source.ChapterMeta(series="JJK", chapter="45", title="Sage", page_count=_PAGES),
            _URL,
        )

        # The connector must never be called on a catalog hit.
        def _boom(*a, **k):
            raise AssertionError("download_chapter called despite a catalog hit")

        monkeypatch.setattr(pipeline.mangaplus, "download_chapter", _boom)

        client = RecordingClient()
        await _run(client, storage, SignallingPredictor(storage), tmp_path)

        assert JobState.ready in client.states
        # The chapter meta reported came from the zip's record.
        chapters = [r["chapter"] for r in client.reports if r.get("chapter")]
        assert chapters and chapters[0].series == "JJK"
        # Pages were still uploaded to the job cache as usual.
        assert any("/pages/" in k for k in storage.written)

    async def test_catalog_miss_falls_back_to_download(
        self, fake_download, tmp_path: Path
    ):
        storage = LocalCatalogStorage(tmp_path / "store")  # empty catalog
        client = RecordingClient()
        await _run(client, storage, SignallingPredictor(storage), tmp_path)
        assert JobState.ready in client.states


def source_module_chapter_id() -> int:
    from svr.download import mangaplus

    return mangaplus.parse_viewer_url(_URL)


class LocalCatalogStorage(TracingStorage):
    """TracingStorage backed by a real LocalStorage for catalog round-trips."""

    def __init__(self, root: Path) -> None:
        super().__init__()
        from svr_api.storage import LocalStorage

        root.mkdir(parents=True, exist_ok=True)
        self._local = LocalStorage(root)

    def put_bytes(self, key, data, content_type) -> None:
        super().put_bytes(key, data, content_type)
        self._local.put_bytes(key, data, content_type)

    def put_file(self, key, path, content_type=None) -> None:
        super().put_file(key, path, content_type)
        self._local.put_file(key, path, content_type)

    def get_bytes(self, key) -> bytes:
        return self._local.get_bytes(key)

    def exists(self, key) -> bool:
        return self._local.exists(key)
