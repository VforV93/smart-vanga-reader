"""The worker must turn detector progress into status reports.

Without this the API sees nothing for the whole detection phase, which
is what let a dead worker look identical to a busy one.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from svr_api.schemas import JobState
from svr_worker.pipeline import _do_detect

from svr.core.schema import Annotation, Box


class RecordingClient:
    def __init__(self) -> None:
        self.reports: list[dict] = []

    async def report(self, job_id, update, *, terminal: bool = False) -> None:
        self.reports.append(update.applied_fields())


class FakeStorage:
    def __init__(self) -> None:
        self.written: list[str] = []

    def put_file(self, key, path, content_type=None) -> None:
        self.written.append(key)


class FakePredictor:
    """Calls on_progress per page, the way per-page detectors do."""

    _device = "cpu"

    def __init__(self, *, report_progress: bool = True) -> None:
        self.report_progress = report_progress
        self.received_callback = None

    def _ensure_loaded(self) -> None:
        pass

    def predict_pages(self, pages, *, on_progress=None):
        self.received_callback = on_progress
        page_list = list(pages)
        anns = []
        for i, p in enumerate(page_list, start=1):
            anns.append(
                Annotation(
                    image=p.name,
                    width=100,
                    height=200,
                    boxes=[Box(cls="panel", xyxy=(1.0, 1.0, 50.0, 50.0), score=0.9)],
                )
            )
            if on_progress is not None and self.report_progress:
                on_progress(i, len(page_list))
        return anns


@pytest.fixture
def scratch(tmp_path: Path) -> Path:
    pages = tmp_path / "pages"
    pages.mkdir()
    for i in range(1, 4):
        (pages / f"{i:03d}.jpg").write_bytes(b"\xff\xd8\xffstub")
    return tmp_path


async def test_each_page_produces_a_progress_report(scratch: Path):
    client, storage, predictor = RecordingClient(), FakeStorage(), FakePredictor()

    await _do_detect("job1", scratch, client, storage, predictor)

    progress = [r["progress"] for r in client.reports if r.get("progress")]
    assert [(p.current, p.total) for p in progress] == [
        (0, 3),  # the phase-start report
        (1, 3),
        (2, 3),
        (3, 3),
    ]


async def test_the_callback_reaches_the_detector(scratch: Path):
    predictor = FakePredictor()
    await _do_detect("job1", scratch, RecordingClient(), FakeStorage(), predictor)
    assert predictor.received_callback is not None


async def test_messages_name_the_page(scratch: Path):
    client = RecordingClient()
    await _do_detect("job1", scratch, client, FakeStorage(), FakePredictor())
    msgs = [r["message"] for r in client.reports if "message" in r]
    assert "Detecting page 2 of 3…" in msgs


async def test_phase_start_still_sets_the_state(scratch: Path):
    client = RecordingClient()
    await _do_detect("job1", scratch, client, FakeStorage(), FakePredictor())
    assert client.reports[0]["state"] is JobState.detecting


async def test_a_detector_that_reports_nothing_still_completes(scratch: Path):
    """magi_v2 batches the whole chapter and cannot report per page.

    Progress is best-effort liveness, so its absence must not break the
    stage — only reduce the API's ability to spot a dead worker.
    """
    client = RecordingClient()
    storage = FakeStorage()
    await _do_detect(
        "job1", scratch, client, storage, FakePredictor(report_progress=False)
    )
    assert len(storage.written) == 3  # predictions still uploaded
    preds = json.loads((scratch / "preds" / "001.json").read_text())
    assert preds["boxes"]
