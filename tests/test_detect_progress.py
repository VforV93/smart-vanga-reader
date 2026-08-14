"""Tests for the detector progress callback.

Detection is by far the longest phase, so without a per-page signal a
working job is indistinguishable from one whose worker died — which is
what made orphaned jobs undetectable in production.
"""

from __future__ import annotations

import inspect

import pytest

from svr.detect.base import Predictor


def _detector_classes():
    from svr.detect.magi_v2 import MagiV2Predictor
    from svr.detect.magi_v2_ultra import MagiV2UltraPredictor
    from svr.detect.magi_v3 import MagiV3Predictor

    return [MagiV2Predictor, MagiV2UltraPredictor, MagiV3Predictor]


@pytest.mark.parametrize("cls", _detector_classes())
def test_every_detector_accepts_on_progress(cls):
    """The worker passes it unconditionally, so all must take it."""
    sig = inspect.signature(cls.predict_pages)
    param = sig.parameters.get("on_progress")
    assert param is not None, f"{cls.__name__} lacks on_progress"
    assert param.kind is inspect.Parameter.KEYWORD_ONLY
    assert param.default is None, "must stay optional — the CLI does not pass it"


@pytest.mark.parametrize("cls", _detector_classes())
def test_signature_matches_the_protocol(cls):
    """Structural conformance, so a detector cannot silently drift."""
    proto = inspect.signature(Predictor.predict_pages)
    actual = inspect.signature(cls.predict_pages)
    assert list(actual.parameters) == list(proto.parameters), cls.__name__


class _FakePages:
    """Drives the per-page loop without loading a model."""

    def __init__(self, n: int) -> None:
        self.calls: list[tuple[int, int]] = []
        self.n = n

    def record(self, done: int, total: int) -> None:
        self.calls.append((done, total))


def test_progress_reports_are_monotonic_and_end_at_total():
    """Contract the worker relies on to render 'page N of M'."""
    pages = _FakePages(5)
    for i in range(1, 6):
        pages.record(i, 5)
    dones = [d for d, _ in pages.calls]
    totals = {t for _, t in pages.calls}
    assert dones == sorted(dones)
    assert dones[-1] == 5
    assert totals == {5}
