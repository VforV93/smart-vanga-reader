"""A running job stops when the API tells it to, and can pick back up.

Workers have no ingress, so there is nowhere to push to. The status
response is the whole channel, and it carries two verdicts worth acting
on: `stop` (nobody is waiting for this chapter) and `hand_off` (this
chapter is openable and someone else's is not).

What matters here is that both unwind *cleanly* — no `ready` report for a
half-detected chapter, no further batches — and that a handed-off chapter
resumes where it left off rather than starting over.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest
from svr_api.jobs import keys
from svr_api.schemas import JobState, JobStatus, WorkerAction, WorkerDirective
from svr_worker.client import (
    JobAbandonedError,
    JobHandedOffError,
    raise_for_directive,
)
from svr_worker.pipeline import _completed_batches, _do_detect

from svr.core.schema import Annotation, Box


def _directive(action: WorkerAction) -> WorkerDirective:
    now = datetime.now(timezone.utc)
    return WorkerDirective(
        action=action,
        status=JobStatus(
            job_id="job1",
            state=JobState.detecting,
            message="…",
            created_at=now,
            updated_at=now,
            pipeline_version="0.0.1",
        ),
    )


class TestRaiseForDirective:
    def test_stop_unwinds_as_abandoned(self):
        with pytest.raises(JobAbandonedError):
            raise_for_directive(_directive("stop"), "job1")

    def test_hand_off_unwinds_as_handed_off(self):
        with pytest.raises(JobHandedOffError):
            raise_for_directive(_directive("hand_off"), "job1")

    def test_continue_does_nothing(self):
        raise_for_directive(_directive("continue"), "job1")

    def test_a_dropped_report_is_not_a_verdict(self):
        """None means the POST never landed, not that anything was decided.

        A worker that quit on one timed-out report would abandon chapters
        people are actually reading.
        """
        raise_for_directive(None, "job1")


class FakeStorage:
    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}

    def put_file(self, key, path, content_type=None) -> None:
        self.blobs[key] = Path(path).read_bytes()


class ScriptedClient:
    """Answers `continue` until the nth report, then the given action."""

    def __init__(self, action: WorkerAction = "continue", *, at: int = 10**6) -> None:
        self._action = action
        self._at = at
        self.reports: list[dict] = []

    async def report(self, job_id, update, *, terminal: bool = False):
        self.reports.append(update.applied_fields())
        if len(self.reports) >= self._at:
            return _directive(self._action)
        return _directive("continue")


class CountingPredictor:
    _device = "cpu"

    def __init__(self) -> None:
        self.batches_run = 0
        self.pages_seen: list[str] = []

    def _ensure_loaded(self) -> None:
        pass

    def predict_pages(self, pages, *, on_progress=None):
        self.batches_run += 1
        self.pages_seen.extend(p.name for p in pages)
        return [
            Annotation(
                image=p.name,
                width=500,
                height=800,
                boxes=[Box(cls="panel", xyxy=(0.0, 0.0, 500.0, 800.0), score=0.9)],
            )
            for p in pages
        ]


_NAMES = [f"{i:03d}.png" for i in range(1, 9)]  # 8 pages → 4 batches of 2


@pytest.fixture
def scratch(tmp_path: Path) -> Path:
    pages = tmp_path / "pages"
    pages.mkdir()
    for name in _NAMES:
        (pages / name).write_bytes(b"page")
    return tmp_path


async def _detect(scratch: Path, client, storage, predictor, chapter, batch_size=2):
    """Drive detection over the fixture chapter."""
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


class TestCompletedBatches:
    """A continuation's entire resume state, derived rather than carried."""

    def test_counts_the_leading_prefix(self, tmp_path: Path):
        preds = tmp_path / "preds"
        preds.mkdir()
        batches = [[Path("001.png"), Path("002.png")], [Path("003.png")]]
        for name in ("001", "002"):
            (preds / f"{name}.json").write_text("{}")

        assert _completed_batches(batches, preds) == 1

    def test_a_half_written_batch_does_not_count(self, tmp_path: Path):
        """It has to be redone whole, or its later pages stay pending."""
        preds = tmp_path / "preds"
        preds.mkdir()
        batches = [[Path("001.png"), Path("002.png")]]
        (preds / "001.json").write_text("{}")

        assert _completed_batches(batches, preds) == 0

    def test_nothing_done_is_zero(self, tmp_path: Path):
        preds = tmp_path / "preds"
        preds.mkdir()
        assert _completed_batches([[Path("001.png")]], preds) == 0


class TestPreemption:
    async def test_stop_halts_at_the_next_batch_boundary(self, scratch: Path, chapter_of):
        """One batch of overshoot is the designed granularity, not a bug."""
        predictor = CountingPredictor()
        # Reports: 1 = phase start, 2 = batch 1 done.
        client = ScriptedClient("stop", at=2)

        with pytest.raises(JobAbandonedError):
            await _detect(scratch, client, FakeStorage(), predictor, chapter_of)

        assert predictor.batches_run == 1

    async def test_hand_off_halts_the_same_way(self, scratch: Path, chapter_of):
        predictor = CountingPredictor()
        client = ScriptedClient("hand_off", at=2)

        with pytest.raises(JobHandedOffError):
            await _detect(scratch, client, FakeStorage(), predictor, chapter_of)

        assert predictor.batches_run == 1

    async def test_the_batch_it_announced_is_still_published(self, scratch: Path, chapter_of):
        """The reader was told batch 1 landed, so batch 1 must be fetchable."""
        storage = FakeStorage()
        client = ScriptedClient("hand_off", at=2)

        with pytest.raises(JobHandedOffError):
            await _detect(scratch, client, storage, CountingPredictor(), chapter_of)

        manifest = json.loads(storage.blobs[keys.manifest_key("job1")])
        detected = [p for p in manifest["pages"] if not p.get("pending")]
        assert len(detected) == 2
        assert manifest["complete"] is False

    async def test_an_uncontended_job_runs_every_batch(self, scratch: Path, chapter_of):
        predictor = CountingPredictor()

        await _detect(scratch, ScriptedClient(), FakeStorage(), predictor, chapter_of)

        assert predictor.batches_run == 4


class TestResume:
    """Rebuilding a continuation's scratch is `test_assembly.py`'s subject:
    a continuation runs the same assembly a fresh job does. What is left
    here is what detection makes of a scratch that is already half full."""

    async def test_a_continuation_picks_up_where_it_stopped(self, scratch: Path, chapter_of):
        """The half-detected chapter is the input to the next run.

        Same scratch stands in for one rebuilt from storage — what the
        continuation actually reads is the preds directory either way.
        """
        first = CountingPredictor()
        with pytest.raises(JobHandedOffError):
            await _detect(
                scratch, ScriptedClient("hand_off", at=2), FakeStorage(), first, chapter_of
            )
        assert first.pages_seen == ["001.png", "002.png"]

        second = CountingPredictor()
        await _detect(scratch, ScriptedClient(), FakeStorage(), second, chapter_of)

        assert second.batches_run == 3  # not 4 — batch 1 is not redone
        assert second.pages_seen == [
            "003.png", "004.png", "005.png", "006.png", "007.png", "008.png",
        ]

    async def test_the_resumed_chapter_completes(self, scratch: Path, chapter_of):
        with pytest.raises(JobHandedOffError):
            await _detect(
                scratch,
                ScriptedClient("hand_off", at=2),
                FakeStorage(),
                CountingPredictor(),
                chapter_of,
            )

        storage = FakeStorage()
        await _detect(scratch, ScriptedClient(), storage, CountingPredictor(), chapter_of)

        manifest = json.loads(storage.blobs[keys.manifest_key("job1")])
        assert manifest["complete"] is True
        assert not any(p.get("pending") for p in manifest["pages"])
        assert len(manifest["pages"]) == 8

    async def test_the_batch_counter_does_not_walk_backwards(self, scratch: Path, chapter_of):
        """A resumed run announcing 0/4 would reset the reader's batch bar."""
        with pytest.raises(JobHandedOffError):
            await _detect(
                scratch,
                ScriptedClient("hand_off", at=2),
                FakeStorage(),
                CountingPredictor(),
                chapter_of,
            )

        client = ScriptedClient()
        await _detect(scratch, client, FakeStorage(), CountingPredictor(), chapter_of)

        counters = [r["batches"] for r in client.reports if r.get("batches")]
        assert [(b.current, b.total) for b in counters] == [(1, 4), (2, 4), (3, 4), (4, 4)]

    async def test_the_resume_report_is_not_read_as_a_batch_boundary(
        self, scratch: Path, chapter_of
    ):
        """Otherwise a continuation hands straight back to the lane it came
        from, and the chapter ping-pongs without ever finishing."""
        with pytest.raises(JobHandedOffError):
            await _detect(
                scratch,
                ScriptedClient("hand_off", at=2),
                FakeStorage(),
                CountingPredictor(),
                chapter_of,
            )

        client = ScriptedClient()
        await _detect(scratch, client, FakeStorage(), CountingPredictor(), chapter_of)

        from svr_api.schemas import JobStatusUpdate

        phase_start = JobStatusUpdate(**{
            k: v for k, v in client.reports[0].items()
        })
        assert phase_start.batches.current == 1  # inherited, not achieved
        assert phase_start.is_batch_boundary() is False
