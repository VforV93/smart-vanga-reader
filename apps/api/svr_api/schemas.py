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

from pydantic import BaseModel, Field

# ── Requests ─────────────────────────────────────────────────────────────

# Lowercase hex SHA-256. Enforced at the schema boundary because the
# hash is a storage key: an unconstrained string would let a submission
# name any object under ``uploads/`` or ``preds/``.
SHA256_HEX = r"^[0-9a-f]{64}$"


class PageRef(BaseModel):
    """One page as the client describes it, before any bytes are sent.

    ``hash`` is the SHA-256 of the page's raw image bytes, computed
    client-side while unpacking the archive. It is a claim, not a fact,
    until ``PUT /chapters/{id}/pages/{hash}`` re-hashes the body and
    compares — which is what keeps the shared prediction cache from
    being poisoned (§4.9).

    ``width``/``height`` come from the client because it has already
    decoded the image to display it, and the API never will: it holds
    no image library and the bytes only pass through it.
    """

    hash: Annotated[str, Field(pattern=SHA256_HEX)]
    name: str
    width: Annotated[int, Field(gt=0)]
    height: Annotated[int, Field(gt=0)]


class ChapterMeta(BaseModel):
    """What the chapter calls itself.

    Labels only — nothing downstream keys on these, which is why they
    are free-form strings rather than a parsed series/volume/number.
    The page count is deliberately absent: it is ``len(pages)`` on the
    submission, and a second copy could only ever disagree with it.
    """

    series: str
    chapter: str
    title: str | None = None
    # The archive the reader opened, kept so a job can be shown back to
    # the person who submitted it in the terms they submitted it.
    filename: str | None = None


class CreateChapterRequest(BaseModel):
    """A negotiation, not an upload: page identities first, bytes after.

    The client sends the ordered page list; the API answers with the
    subset whose bytes it actually needs (:class:`ChapterSubmitResponse`).
    Everything already in the cross-user prediction cache is skipped, so
    a chapter that overlaps one already processed uploads only its
    differences (§4.9).

    The upper bound on ``pages`` is ``SVR_MAX_PAGES_PER_CHAPTER`` and is
    checked in the route, since it is configuration rather than shape.
    """

    pages: Annotated[list[PageRef], Field(min_length=1)]
    chapter: ChapterMeta


# ── Job status ───────────────────────────────────────────────────────────


class JobState(str, Enum):
    queued = "queued"
    # Receiving page bytes from the client that submitted the chapter.
    # It kept the name it had when the *server* did the fetching: the
    # phase still means "the pages are being assembled", the direction
    # reversed with the pivot (§4.10), and a renamed state would have
    # broken every stored status.json for a cosmetic gain.
    downloading = "downloading"
    detecting = "detecting"
    ready = "ready"
    failed = "failed"


TERMINAL_STATES: frozenset[JobState] = frozenset({JobState.ready, JobState.failed})

# States only a worker that has claimed the job can set. Silence in one
# of these means the worker is gone, which is what the registry's stale
# reaper keys on. `queued` is deliberately absent: it has no owner yet —
# and so is `downloading`, since the pivot. A job receiving uploads is
# owned by the browser, not a worker, and reaping it as `interrupted`
# would blame a worker that was never involved; the registry's
# upload sweep drops it as `abandoned` instead.
CLAIMED_STATES: frozenset[JobState] = frozenset({JobState.detecting})


class JobProgress(BaseModel):
    current: int
    total: int


# The first five are legacy-only: no live path emits them since the
# pivot (the connectors that raised them are gone, and detector crashes
# land as `internal`). They stay in the Literal because stored
# status.json files carry them, and the registry treats an unparseable
# status as an absent job — removing a member would silently discard
# every chapter that ever failed with it.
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
    # Recorded from the submission, so the status card can name the
    # chapter it is waiting on. Null for jobs stored before the pivot,
    # whose metadata was scraped rather than supplied — those status.json
    # objects must keep loading, so this cannot become required.
    chapter: ChapterMeta | None = None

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


class ChapterSubmitResponse(BaseModel):
    """The answer to a negotiation: the job, and what it still needs.

    ``needed_pages`` is the subset of the submitted hashes whose bytes
    the server does not already hold — neither as a prediction in the
    cross-user cache nor as an upload against this job. The client
    ``PUT``s exactly those and nothing else; an empty list means the
    chapter is answerable from cache and is queued already.
    """

    status: JobStatus
    needed_pages: list[str]


class PageManifest(BaseModel):
    """``jobs/{id}/pages.json`` — the submission, as persisted (§4.8).

    Written once at create time and never rewritten, because it is what
    the job *is*: change a page and the id changes with it. The worker
    reads it to know the page order and filenames, since nothing else in
    storage records them — uploads are keyed by content hash, which is
    orderless by construction.
    """

    chapter: ChapterMeta
    pages: list[PageRef]
    # Deliberately NOT persisted: the negotiate-time needed_pages answer.
    # It goes stale the moment anyone else's job fills the cache, and on
    # a resume it would miss the predictions the first run cached — the
    # worker probes the cache per page instead, which is always current.


# ── Worker protocol (internal; not part of the browser-facing API) ───────


class QueuedJob(BaseModel):
    """A claim handed to a worker by ``GET /internal/jobs/next``.

    Deliberately minimal — everything else the worker needs it reads
    from storage or its own config. Keeping the claim small is what
    lets a Valkey queue replace the in-memory one later without the
    worker noticing.
    """

    job_id: str
    # A continuation: the chapter is already assembled and openable, and
    # what is left is the batches after the first. The worker rebuilds
    # its scratch from storage, since the claim may land on a different
    # worker than the one that started the chapter.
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
