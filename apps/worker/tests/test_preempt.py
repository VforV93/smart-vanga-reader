"""A running job stops when the API says nobody is waiting for it.

Workers have no ingress, so there is nowhere to push a cancellation to.
The status response is the whole channel: the pipeline checks it at each
stage boundary and unwinds. What matters here is that it unwinds
*cleanly* — no `ready` report for a half-detected chapter, no further
batches, and scratch still cleared.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest
from PIL import Image
from svr_api.schemas import JobError, JobState, JobStatus
from svr_worker.client import JobAbandonedError, is_abandoned
from svr_worker.pipeline import _do_detect

from svr.core.schema import Annotation, Box


def _status(state: JobState, error_code: str | None = None) -> JobStatus:
    now = datetime.now(timezone.utc)
    return JobStatus(
        job_id="job1",
        state=state,
        message="…",
        source_url="https://mangakatana.com/manga/x.1/c1",
        created_at=now,
        updated_at=now,
        pipeline_version="0.0.1",
        error=(
            JobError(code=error_code, message="dropped") if error_code else None
        ),
    )


class TestIsAbandoned:
    def test_dropped_status_says_stop(self):
        assert is_abandoned(_status(JobState.failed, "abandoned")) is True

    def test_a_dropped_report_is_not_a_verdict(self):
        """None means the POST never landed, not that the reader left.

        A worker that quit on one timed-out report would abandon
        chapters people are actually reading — strictly worse than the
        wasted CPU this exists to save.
        """
        assert is_abandoned(None) is False

    def test_other_failures_are_not_a_stop_signal(self):
        """`interrupted` is the reaper guessing. The worker knows better."""
        assert is_abandoned(_status(JobState.failed, "interrupted")) is False

    def test_a_healthy_job_keeps_going(self):
        assert is_abandoned(_status(JobState.detecting)) is False


class FakeStorage:
    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}

    def put_file(self, key, path, content_type=None) -> None:
        self.blobs[key] = Path(path).read_bytes()


class DroppingClient:
    """Answers `abandoned` from the nth report onwards."""

    def __init__(self, drop_from: int) -> None:
        self._drop_from = drop_from
        self.reports: list[dict] = []

    async def report(self, job_id, update, *, terminal: bool = False):
        self.reports.append(update.applied_fields())
        if len(self.reports) >= self._drop_from:
            return _status(JobState.failed, "abandoned")
        return _status(JobState.detecting)


class CountingPredictor:
    _device = "cpu"

    def __init__(self) -> None:
        self.batches_run = 0

    def _ensure_loaded(self) -> None:
        pass

    def predict_pages(self, pages, *, on_progress=None):
        self.batches_run += 1
        return [
            Annotation(
                image=p.name,
                width=500,
                height=800,
                boxes=[Box(cls="panel", xyxy=(0.0, 0.0, 500.0, 800.0), score=0.9)],
            )
            for p in pages
        ]


@pytest.fixture
def scratch(tmp_path: Path) -> Path:
    pages = tmp_path / "pages"
    pages.mkdir()
    for i in range(1, 9):  # 8 pages → 4 batches of 2
        Image.new("RGB", (500, 800), "white").save(pages / f"{i:03d}.png")
    return tmp_path


class TestDetectPreemption:
    async def test_detection_stops_at_the_next_batch_boundary(self, scratch: Path):
        """One batch of overshoot is the designed granularity, not a bug."""
        storage = FakeStorage()
        predictor = CountingPredictor()
        # Reports: 1 = phase start, 2 = batch 1 done. Drop at batch 1.
        client = DroppingClient(drop_from=2)

        with pytest.raises(JobAbandonedError):
            await _do_detect("job1", scratch, client, storage, predictor, 2)

        assert predictor.batches_run == 1

    async def test_the_batch_it_announced_is_still_published(self, scratch: Path):
        """The reader was told batch 1 landed, so batch 1 must be fetchable."""
        from svr_api.jobs import keys

        storage = FakeStorage()
        client = DroppingClient(drop_from=2)

        with pytest.raises(JobAbandonedError):
            await _do_detect(
                "job1", scratch, client, storage, CountingPredictor(), 2
            )

        assert keys.manifest_key("job1") in storage.blobs

    async def test_a_watched_job_runs_every_batch(self, scratch: Path):
        client = DroppingClient(drop_from=999)
        predictor = CountingPredictor()

        await _do_detect("job1", scratch, client, storage_ := FakeStorage(), predictor, 2)

        assert predictor.batches_run == 4
        assert storage_.blobs
