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

from collections.abc import Iterable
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

    def predict_pages(self, pages: Iterable[Path]) -> list[Annotation]:
        """Run the detector on each page and return one Annotation per input."""
