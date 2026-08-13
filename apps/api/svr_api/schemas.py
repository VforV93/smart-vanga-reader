"""Pydantic models — the wire contract for the API.

Mirrors §4.2 of docs/webapp-architecture.md. TypeScript types for the
frontend are generated from the OpenAPI schema derived from this file,
so keep field names / types in sync with the reader manifest producer
(:mod:`svr.reader.manifest`).
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Annotated, Literal

from pydantic import BaseModel, Field, HttpUrl


# ── Requests ─────────────────────────────────────────────────────────────


class CreateChapterRequest(BaseModel):
    url: Annotated[HttpUrl, Field(description="MangaKatana chapter URL")]


# ── Job status ───────────────────────────────────────────────────────────


class JobState(str, Enum):
    queued = "queued"
    downloading = "downloading"
    detecting = "detecting"
    ready = "ready"
    failed = "failed"


TERMINAL_STATES: frozenset[JobState] = frozenset({JobState.ready, JobState.failed})


class JobProgress(BaseModel):
    current: int
    total: int


ErrorCode = Literal[
    "invalid_url",
    "source_unreachable",
    "chapter_not_found",
    "download_failed",
    "detect_failed",
    "interrupted",
    "internal",
]


class JobError(BaseModel):
    code: ErrorCode
    message: str  # user-safe; full traceback lives in {job_dir}/error.log


class ChapterMeta(BaseModel):
    series: str
    chapter: str
    title: str | None = None
    page_count: int


class ModelInfo(BaseModel):
    """Which detector produced the manifest for this job. Captured at
    submit time so a cached job is traceable back to a model version
    even after upgrades.
    """
    name: Literal["magi_v2", "magi_v2_ultra", "magi_v3", "magi_v3_vanilla"] = "magi_v2"
    revision: str = "unknown"
    device: Literal["cuda", "mps", "cpu"]


class JobStatus(BaseModel):
    job_id: str
    state: JobState
    message: str  # always present, user-facing
    progress: JobProgress | None = None
    error: JobError | None = None
    chapter: ChapterMeta | None = None
    source_url: str

    # Metadata (§4.15)
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None = None
    model: ModelInfo
    pipeline_version: str

    # Per-state timings. The registry stamps ``state_started_at`` each
    # time the state changes and rolls the previous state's elapsed
    # milliseconds into ``state_durations_ms`` keyed by state name. The
    # frontend uses ``state_started_at`` + ``progress`` to render an ETA
    # for the current phase (``elapsed / current * (total - current)``)
    # and ``state_durations_ms`` to show completed-phase timings.
    state_started_at: datetime | None = None
    state_durations_ms: dict[str, int] = Field(default_factory=dict)


# ── Manifest (mirrors svr.reader.manifest) ───────────────────────────────


# The subset of svr.core.schema.CLASSES that can carry a discrete
# utterance the reader uncovers one click at a time. ``sfx`` is
# deliberately absent — onomatopoeia is painted into the art and has no
# reading position. Mirrors ``svr.reader.manifest.REVEAL_CLASSES``.
RevealClass = Literal[
    "speech_balloon",
    "narration_box",
    "thought_balloon",
    "text",
]


class TextBox(BaseModel):
    """One utterance the reader uncovers per click, in reading order."""

    cls: RevealClass
    xyxy: tuple[float, float, float, float]
    bridge_to: int | None = None


class Panel(BaseModel):
    xyxy: tuple[float, float, float, float]
    texts: list[TextBox]  # reading order; reveal units only


class Box(BaseModel):
    """Every raw detection on the page, whatever its class.

    ``cls`` is a plain ``str`` rather than a Literal because detectors
    emit fine-tune pseudo-classes (``balloon``/``face``/``tail``) beyond
    ``svr.core.schema.CLASSES``, and the reader colour-codes whatever it
    is handed. ``reveal`` is true iff this box also appears in some
    ``Panel.texts``, so the reader draws the unordered overlays as
    ``boxes.filter(b => !b.reveal)`` without re-deriving anything.
    """

    cls: str
    xyxy: tuple[float, float, float, float]
    score: float
    reveal: bool


class Page(BaseModel):
    image: str
    width: int
    height: int
    panels: list[Panel]
    boxes: list[Box]
    skip: bool = False


class Manifest(BaseModel):
    chapter: str
    pages_base: str  # absolute URL when served over the API (§4.7 in the doc)
    pages: list[Page]
