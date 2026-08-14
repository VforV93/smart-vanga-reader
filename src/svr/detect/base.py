"""Common surface for detector implementations.

The API's job runner and the ``svr-detect`` CLI both drive a predictor
without caring which model family it wraps. Codifying that as a
Protocol lets consumers annotate the value they receive (``predictor:
Predictor``) instead of falling back to duck typing with an "untyped to
avoid heavy import" apology comment.

Only the members callers actually reach for live in the Protocol —
``predict_pages`` for inference, ``_ensure_loaded`` for lifespan warm-up,
and ``_device`` for the model-info payload we surface to clients. Model-
specific configuration knobs (adapter paths, beam widths, NMS
thresholds) stay on the concrete classes.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Protocol, runtime_checkable

from svr.core.schema import Annotation


@runtime_checkable
class Predictor(Protocol):
    """Minimal interface every detector exposes to the pipeline.

    ``_device`` starts as ``None`` before the first
    :meth:`_ensure_loaded` call. Consumers that display it (the API's
    ``ModelInfo`` payload) must be prepared for that case; see
    ``apps/api/svr_api/routes/chapters.py``.
    """

    _device: object

    def _ensure_loaded(self) -> None:
        """Load model weights + processor. Idempotent."""

    def predict_pages(
        self,
        pages: Iterable[Path],
        *,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> list[Annotation]:
        """Run the detector on each page and return one Annotation per input.

        ``on_progress(done, total)`` is invoked as pages complete
        (1-indexed), mirroring ``svr.download.download_chapter``. It
        exists because detection is the longest phase by far, and
        without it a caller cannot distinguish "working" from "hung" —
        which is the whole difficulty of supervising a remote worker.

        **Granularity is detector-dependent.** Detectors that process
        pages independently report after each one. ``magi_v2`` runs the
        chapter as a single batch to keep its chapter-wide association
        bookkeeping valid, so it can only report completion. Callers
        must treat this as best-effort liveness, not a guarantee of
        even pacing.
        """
