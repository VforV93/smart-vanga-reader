"""Detection runs in batches, and each batch publishes a readable manifest.

This is the whole point of the batched pipeline: a reader must be able to
open the chapter after the *first* batch rather than the last. That only
holds if the manifest is republished per batch, names every page from the
start, and lands in storage before the status report that announces it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from svr_api.jobs import keys
from svr_worker.pipeline import _do_detect

from svr.core.schema import Annotation, Box

_NAMES = [f"{i:03d}.png" for i in range(1, 8)]  # 7 — deliberately not a multiple of 2


class FakeStorage:
    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}

    def put_file(self, key, path, content_type=None) -> None:
        self.blobs[key] = Path(path).read_bytes()


class RecordingClient:
    """Records reports, and the manifest visible in storage at that moment.

    The snapshot is the assertion that matters for correctness: a client
    told "batch 2 is done" must never be able to fetch a manifest that
    still says otherwise.
    """

    def __init__(self, storage: FakeStorage) -> None:
        self.storage = storage
        self.reports: list[dict] = []
        self.manifest_at_report: list[dict | None] = []

    async def report(self, job_id, update, *, terminal: bool = False) -> None:
        self.reports.append(update.applied_fields())
        raw = self.storage.blobs.get(keys.manifest_key(job_id))
        self.manifest_at_report.append(json.loads(raw) if raw else None)


class FakePredictor:
    _device = "cpu"

    def __init__(self) -> None:
        self.batch_sizes: list[int] = []

    def _ensure_loaded(self) -> None:
        pass

    def predict_pages(self, pages, *, on_progress=None):
        page_list = list(pages)
        self.batch_sizes.append(len(page_list))
        return [
            Annotation(
                image=p.name,
                width=500,
                height=800,
                boxes=[Box(cls="panel", xyxy=(0.0, 0.0, 500.0, 800.0), score=0.9)],
            )
            for p in page_list
        ]


@pytest.fixture
def scratch(tmp_path: Path) -> Path:
    """A job's working directory, pages already assembled into it.

    Stub bytes rather than real images: nothing in detection opens a
    page any more. Dimensions reach the manifest from the submitted page
    list, which is what lets a page answered by the prediction cache
    appear in the chapter without ever having been downloaded.
    """
    pages = tmp_path / "pages"
    pages.mkdir()
    for name in _NAMES:
        (pages / name).write_bytes(b"page")
    return tmp_path


async def _detect(scratch: Path, batch_size: int, chapter):
    storage = FakeStorage()
    client = RecordingClient(storage)
    predictor = FakePredictor()
    await _do_detect(
        "job1",
        scratch,
        client,
        storage,
        predictor,
        batch_size,
        chapter=chapter(_NAMES),
        detector="magi_v2",
        revision="step-12000",
    )
    return client, storage, predictor


async def test_pages_are_handed_to_the_detector_in_batches(scratch: Path, chapter_of):
    _, _, predictor = await _detect(scratch, 2, chapter_of)
    assert predictor.batch_sizes == [2, 2, 2, 1]


async def test_batch_counters_are_reported(scratch: Path, chapter_of):
    client, _, _ = await _detect(scratch, 2, chapter_of)
    batches = [r["batches"] for r in client.reports if r.get("batches")]
    assert [(b.current, b.total) for b in batches] == [
        (0, 4),  # phase start
        (1, 4),
        (2, 4),
        (3, 4),
        (4, 4),
    ]


async def test_the_manifest_is_published_before_the_batch_is_announced(
    scratch: Path, chapter_of
):
    client, _, _ = await _detect(scratch, 2, chapter_of)

    # Pair each batch-completion report with the manifest a client could
    # have fetched at that instant.
    for report, manifest in zip(
        client.reports, client.manifest_at_report, strict=True
    ):
        done = report.get("batches")
        if done is None or done.current == 0:
            continue
        assert manifest is not None
        detected = [p for p in manifest["pages"] if not p.get("pending")]
        assert len(detected) >= min(done.current * 2, 7)


async def test_every_intermediate_manifest_names_the_whole_chapter(
    scratch: Path, chapter_of
):
    client, _, _ = await _detect(scratch, 2, chapter_of)
    seen = [m for m in client.manifest_at_report if m]
    assert seen, "no manifest was published"
    for manifest in seen:
        assert len(manifest["pages"]) == 7
        assert manifest["batch_size"] == 2


async def test_the_final_manifest_is_complete(scratch: Path, chapter_of):
    _, storage, _ = await _detect(scratch, 2, chapter_of)
    manifest = json.loads(storage.blobs[keys.manifest_key("job1")])
    assert manifest["complete"] is True
    assert not any(p.get("pending") for p in manifest["pages"])
    assert len(manifest["pages"]) == 7


async def test_a_batch_larger_than_the_chapter_is_one_batch(scratch: Path, chapter_of):
    client, _, predictor = await _detect(scratch, 50, chapter_of)
    assert predictor.batch_sizes == [7]
    batches = [r["batches"] for r in client.reports if r.get("batches")]
    assert [(b.current, b.total) for b in batches] == [(0, 1), (1, 1)]
