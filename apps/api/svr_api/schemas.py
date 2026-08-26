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
    url: Annotated[
        HttpUrl,
        Field(
            description=(
                "Chapter URL. Normally a MangaPlus viewer URL "
                "(https://mangaplus.shueisha.co.jp/viewer/{chapterId}), which "
                "GET /titles/{titleId}/chapters hands back ready-made."
            )
        ),
    ]


# ── Search (MangaPlus) ───────────────────────────────────────────────────


class TitleSummary(BaseModel):
    """One series in a search result."""

    title_id: int
    name: str
    author: str
    language: str  # MangaPlus language code, e.g. "eng"
    portrait_image_url: str | None = None
    # Same vocabulary as CatalogTitle.status and KatanaTitleSummary.status.
    # Only the catalog knows it: upstream's title list carries no
    # publishing state, so a search result we do not hold locally stays
    # "unknown" rather than costing a per-title upstream call to fill in.
    status: str = "unknown"


class SearchResponse(BaseModel):
    query: str
    titles: list[TitleSummary]


class ChapterSummary(BaseModel):
    """One chapter of a series, ready to submit.

    ``viewer_url`` is what the client POSTs to ``/chapters`` — the
    frontend never has to know how a chapter id becomes a URL.
    """

    chapter_id: int
    name: str  # the source's own label, e.g. "#600"
    chapter: str  # normalized for display, e.g. "600"
    sub_title: str | None = None
    thumbnail_url: str | None = None
    viewer_url: str
    # Listed by the source but only served to its subscribers. Submitting
    # one fails, so the reader shows it locked instead of offering it.
    locked: bool = False
    # Held in the pre-built catalog, so opening it skips the source and is
    # fast. Purely informational for the reader.
    archived: bool = False


class TitleChaptersResponse(BaseModel):
    title: TitleSummary
    overview: str | None = None
    chapters: list[ChapterSummary]
    # Reported by the source and reflecting the *API's* egress IP, not the
    # browser's. Surfaced because chapter availability varies by region,
    # so a support question about a missing chapter starts here.
    region_code: str | None = None
    viewing_period_description: str | None = None
    # True when this list was served from the pre-built catalog rather
    # than fetched live from the source.
    from_catalog: bool = False


# ── Search (MangaKatana) ─────────────────────────────────────────────────


class KatanaChapterSummary(BaseModel):
    """One MangaKatana chapter, ready to submit.

    ``viewer_url`` is the site's own chapter href, accepted verbatim by
    ``POST /chapters`` — same contract as :class:`ChapterSummary`.
    """

    name: str  # the site's own label, e.g. "Chapter 1190: Wailing Void"
    chapter: str  # the number out of the URL — opaque, may be "1053.4"
    viewer_url: str
    # The site's own update date as written, e.g. "Aug-07-2026".
    released_at: str | None = None


class KatanaTitleSummary(BaseModel):
    """One MangaKatana series in a search result."""

    slug: str  # e.g. "one-piece.49"; series ids are slugs, not ints
    name: str
    cover_url: str | None = None
    # Authors and artists joined with ", ", as in TitleSummary.author.
    # Often empty on a fresh search — the source's search page names no
    # author — and filled in server-side a few seconds later, which is why
    # the frontend refetches a search once or twice. Chapter-list
    # responses always carry it.
    author: str = ""
    # Same vocabulary as CatalogTitle.status, so one renderer covers both.
    status: str = "unknown"
    # The newest chapters the search page shows — up to 3, newest first.
    latest_chapters: list[KatanaChapterSummary] = []


class KatanaSearchResponse(BaseModel):
    query: str
    titles: list[KatanaTitleSummary]


class KatanaTitleChaptersResponse(BaseModel):
    title: KatanaTitleSummary
    chapters: list[KatanaChapterSummary]  # oldest first, matching MangaPlus


# ── Catalog (§ pre-built series held in storage) ─────────────────────────


class CatalogTitle(BaseModel):
    """One series held in the pre-built catalog."""

    title_id: int
    name: str
    author: str
    portrait_image_url: str | None = None
    chapter_count: int
    archived_count: int
    # Publishing status (ongoing / completed / …) and when this title was
    # first archived. Optional so an index written before these existed
    # still loads.
    status: str = "unknown"
    downloaded_at: str | None = None


class CatalogResponse(BaseModel):
    titles: list[CatalogTitle]


# ── Job status ───────────────────────────────────────────────────────────


class JobState(str, Enum):
    queued = "queued"
    downloading = "downloading"
    detecting = "detecting"
    ready = "ready"
    failed = "failed"


TERMINAL_STATES: frozenset[JobState] = frozenset({JobState.ready, JobState.failed})

# States only a worker that has claimed the job can set. Silence in one
# of these means the worker is gone, which is what the registry's stale
# reaper keys on. `queued` is deliberately absent: it has no owner yet.
CLAIMED_STATES: frozenset[JobState] = frozenset(
    {JobState.downloading, JobState.detecting}
)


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
    "abandoned",
    "internal",
]

# Failures where nothing was ever decided about the chapter, so a
# re-submission must rebuild rather than replay the cached failure.
# `interrupted` is a worker that died holding a claim; `abandoned` is a
# reader who left before the job was claimed. Both differ from a genuine
# verdict like `chapter_not_found`, which §4.9 deliberately refuses to
# auto-retry.
RETRYABLE_ERROR_CODES: frozenset[str] = frozenset({"interrupted", "abandoned"})


class JobError(BaseModel):
    code: ErrorCode
    message: str  # user-safe; full traceback lives in {job_dir}/error.log


class ChapterMeta(BaseModel):
    series: str
    chapter: str
    title: str | None = None
    page_count: int


class ModelInfo(BaseModel):
    """Which detector produced the manifest for this job.

    Reported by the worker when it claims the job — the API loads no
    model and could only guess. Recorded so a cached chapter stays
    traceable to the model version that built it, even after upgrades.
    """
    name: Literal["magi_v2", "magi_v2_ultra", "magi_v3", "magi_v3_vanilla"] = "magi_v2"
    revision: str = "unknown"
    device: Literal["cuda", "mps", "cpu"]


class JobStatus(BaseModel):
    job_id: str
    state: JobState
    message: str  # always present, user-facing
    progress: JobProgress | None = None
    # Detection batch counter: ``current`` batches of pages are panelled
    # out of ``total``. Non-null only during/after detection. The reader
    # becomes openable as soon as ``current >= 1`` — that is the whole
    # point of batching, so the frontend keys its early navigation on it
    # rather than waiting for ``state == ready``.
    batches: JobProgress | None = None
    error: JobError | None = None
    chapter: ChapterMeta | None = None
    source_url: str

    # Metadata (§4.15)
    created_at: datetime
    updated_at: datetime
    finished_at: datetime | None = None
    # Null until a worker claims the job. The API no longer loads a
    # detector, so at submit time nothing here knows which model will
    # run — the worker reports it when it starts, which is also the
    # only answer that stays true if workers are upgraded mid-queue.
    model: ModelInfo | None = None
    pipeline_version: str

    # Per-state timings. The registry stamps ``state_started_at`` each
    # time the state changes and rolls the previous state's elapsed
    # milliseconds into ``state_durations_ms`` keyed by state name. The
    # frontend uses ``state_started_at`` + ``progress`` to render an ETA
    # for the current phase (``elapsed / current * (total - current)``)
    # and ``state_durations_ms`` to show completed-phase timings.
    state_started_at: datetime | None = None
    state_durations_ms: dict[str, int] = Field(default_factory=dict)


# ── Worker protocol (internal; not part of the browser-facing API) ───────


class QueuedJob(BaseModel):
    """A claim handed to a worker by ``GET /internal/jobs/next``.

    Deliberately minimal — everything else the worker needs it reads
    from storage or its own config. Keeping the claim small is what
    lets a Valkey queue replace the in-memory one later without the
    worker noticing.
    """

    job_id: str
    source_url: str
    # A continuation: the chapter is already downloaded and openable, and
    # what is left is the batches after the first. The worker rebuilds
    # its scratch from storage instead of re-fetching from the source,
    # since the claim may land on a different worker than the one that
    # downloaded it.
    resume: bool = False


class JobStatusUpdate(BaseModel):
    """A partial status update pushed by a worker.

    Only fields the client explicitly sends are applied — pydantic's
    ``model_fields_set`` distinguishes "leave alone" from "set to null",
    which matters because clearing ``progress`` at the end of a phase and
    not mentioning it are different intentions.

    The field list is the worker's entire write surface: it cannot touch
    ``created_at``, ``job_id``, timings, or anything else the API owns.
    """

    state: JobState | None = None
    message: str | None = None
    progress: JobProgress | None = None
    batches: JobProgress | None = None
    error: JobError | None = None
    chapter: ChapterMeta | None = None
    model: ModelInfo | None = None

    def applied_fields(self) -> dict[str, object]:
        """The explicitly-set fields, as model instances (not dicts).

        ``model_dump`` would recurse nested models into plain dicts, and
        ``JobStatus.model_copy(update=…)`` does not re-validate — so the
        status would end up holding dicts where models belong.
        """
        return {name: getattr(self, name) for name in self.model_fields_set}

    def is_batch_boundary(self) -> bool:
        """Whether this report announces a completed detection batch.

        The only moment a worker can be asked to hand the rest of a
        chapter back, so it has to be exact in both directions:

        * an explicitly-sent ``batches`` counter, because a mid-batch
          heartbeat leaves ``JobStatus.batches`` showing the last
          completed batch and the stored status cannot tell the two
          apart;
        * and *not* a state transition. A resumed chapter opens its
          detection phase by announcing the batches it inherited, which
          otherwise reads as "I just finished batch 3" and would hand the
          job straight back to the queue it came from.
        """
        return (
            "state" not in self.model_fields_set
            and "batches" in self.model_fields_set
            and self.batches is not None
            and self.batches.current >= 1
        )


WorkerAction = Literal["continue", "stop", "hand_off"]


class WorkerDirective(BaseModel):
    """The API's answer to a worker's status push.

    Workers have no HTTP ingress, so this response is the *only* channel
    to a job that is already running. Internal-only, and the internal
    router is excluded from the OpenAPI schema, so none of this reaches
    ``api.generated.ts``.

    ``action`` is what the worker does next:

    * ``continue`` — nothing to see, carry on.
    * ``stop`` — the job was dropped because nobody is waiting for it
      (§4.16). The API has already set the terminal state.
    * ``hand_off`` — the chapter is openable and someone else's is not.
      Stop after the batch just published; the continuation is already
      queued behind the fresh work that displaced it.
    """

    status: JobStatus
    action: WorkerAction = "continue"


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
    # True while this page is downloaded but not yet detected. Its
    # ``panels``/``boxes`` are empty and the reader draws a placeholder
    # rather than treating it as a panel-less filler page.
    pending: bool = False


class Manifest(BaseModel):
    chapter: str
    pages_base: str  # absolute URL when served over the API (§4.7 in the doc)
    # False while any page is still ``pending``. The reader polls the
    # manifest until this flips, then stops.
    complete: bool = True
    batch_size: int = 1  # pages per detection batch; drives the reader's batch bar
    pages: list[Page]
