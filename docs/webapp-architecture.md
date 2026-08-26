# Smart Vanga Reader — Web App Architecture Plan

**Status:** Implemented, then superseded in part by the deployment work.
The design below is what was built for the single-machine phase. Where it
and reality now differ, the differences are called out inline and the
authority is `docs/deployment.md`. Nothing here is aspirational: the
callouts mark what *changed*, not what is planned.
**Scope:** Design of the browser-facing web application that wraps the existing `svr` pipeline (`download` → `detect` → `reader manifest`) so users can paste a MangaKatana chapter URL and read it immediately.

---

## 1. Goals & non-goals

### Goals

- Single-page web app: paste a MangaKatana chapter URL, watch a live progress card, then read the chapter in the existing panel-aware reader.
- Reuse the existing Python `svr` pipeline as-is (`svr.download`, `svr.detect.magi_v2`, `svr.reader.manifest`).
- Reuse the existing `web/reader.{html,css,js}` viewer with **no port**, mounted via `<iframe>`.
- Deterministic job IDs so re-pasting the same URL is a cache hit.
- Real-time progress via Server-Sent Events, with human-readable messages the server owns.
- Keep the two apps (`api`, `web`) cleanly separated in a monorepo layout.

### Non-goals (this phase)

- **No user accounts, no chapter library, no history.** The app is stateless from the user's perspective.
- **No persistent DB.** Postgres migration planned for later. Artifacts are no longer on
  the filesystem either — everything durable lives in object storage behind
  `svr_api.storage.Storage` (DigitalOcean Spaces in every environment, separated by key
  prefix; local disk only for offline tests).
- **No explicit cache invalidation UI.** Cache = "the folder exists"; retry = "delete + re-run" (only on `failed` state).
- ~~**No queue of >1 job.** A single semaphore serializes the pipeline. Extra requests wait.~~
  **Superseded.** There is a real queue (`svr_api/jobs/queue.py`) that workers claim from.
  It is still in-process memory, and bounded by `SVR_MAX_QUEUE_DEPTH`.
- ~~**No horizontal scale.** Single process, single machine, single GPU/CPU.~~
  **Partly superseded.** ML runs in a separate deployable (`apps/worker`) that scales
  independently. The *API* is still pinned to one instance, because the queue lives in its
  memory — replacing `InMemoryQueue` with a Valkey-backed one is what lifts that.
- ~~**No auth, no rate limiting.** Local / trusted-network deploy.~~
  **Superseded.** The deployment is public: submissions are rate-limited per client, the
  queue is depth-capped, request bodies are size-capped, and `/internal/*` (the worker
  protocol) is behind a shared bearer token and is not publicly routed.

---

## 2. High-level architecture

```
                     ┌────────────────────────────────────────┐
                     │  Browser                               │
                     │                                        │
                     │   apps/web (React + Vite)              │
                     │     /             — home + input       │
                     │     /read/:jobId  — <iframe> reader    │
                     │                                        │
                     └───────────────┬────────────────────────┘
                                     │  HTTP (fetch + SSE)
                     ┌───────────────▼────────────────────────┐
                     │  apps/api  (FastAPI, no torch)         │
                     │                                        │
                     │   POST /chapters                       │
                     │   GET  /jobs/{id}                      │
                     │   GET  /jobs/{id}/events   (SSE)       │
                     │   GET  /chapters/{id}/manifest         │
                     │   GET  /chapters/{id}/pages/{file}     │
                     │   ── internal, token-guarded ──        │
                     │   GET  /internal/jobs/next   (claim)   │
                     │   POST /internal/jobs/{id}/status      │
                     │                                        │
                     │   ┌────────────────────────────────┐   │
                     │   │ JobRegistry                    │   │
                     │   │  – in-memory {id → JobStatus}  │   │
                     │   │  – SSE fan-out queues          │   │
                     │   │  – writes through Storage      │   │
                     │   └────────────────────────────────┘   │
                     │   ┌────────────────────────────────┐   │
                     │   │ InMemoryQueue (depth-capped)   │   │
                     │   └───────────▲────────────────────┘   │
                     └───────────────┼────────────────────────┘
                                     │ long-poll claim
                                     │ push status
                     ┌───────────────┴────────────────────────┐
                     │  apps/worker  (no HTTP ingress)        │
                     │   1. download  (svr.download.*)        │
                     │   2. detect    (svr.detect.*)          │
                     │   3. manifest  (svr.reader.*)          │
                     │   weights fetched from object storage  │
                     └───────────────┬────────────────────────┘
                                     │
                     ┌───────────────▼────────────────────────┐
                     │  Storage  (Spaces, or local disk)      │
                     │    {prefix}jobs/{jobId}/status.json    │
                     │                        pages/*.jpg     │
                     │                        preds/*.json    │
                     │                        manifest.json   │
                     │    models/{detector}/{revision}/…      │
                     └────────────────────────────────────────┘
```

**Changed from the original design.** ML no longer runs in-process. It moved to
`apps/worker`, so the API container carries no torch and can be redeployed without
touching the ML environment. Workers have no HTTP ingress on the target platform, so the
direction is inverted: the worker long-polls for a claim and pushes progress back through
`/internal/*`, which the API applies via the *same* `registry.update()` the in-process
pipeline used — SSE fan-out is untouched. The `Semaphore(1)` that serialized the pipeline
is gone; concurrency is now `SVR_WORKER_CONCURRENCY` on the worker.

---

## 3. Repository layout

Proposed:

```
smart-vanga-reader/
├── apps/
│   ├── api/                    # FastAPI service
│   │   ├── pyproject.toml      # depends on ../../ (svr) via path
│   │   ├── svr_api/
│   │   │   ├── main.py         # FastAPI app + lifespan (model load)
│   │   │   ├── config.py       # env-driven settings (pydantic-settings)
│   │   │   ├── schemas.py      # Pydantic request/response models
│   │   │   ├── jobs/
│   │   │   │   ├── ids.py      # URL normalize + jobId hash
│   │   │   │   ├── registry.py # in-memory + on-disk status
│   │   │   │   ├── runner.py   # semaphore + pipeline orchestration
│   │   │   │   └── events.py   # SSE fan-out
│   │   │   ├── routes/
│   │   │   │   ├── chapters.py # POST /chapters, GET manifest, GET pages
│   │   │   │   └── jobs.py     # GET /jobs/{id}, GET /jobs/{id}/events
│   │   │   └── deps.py         # DI: get_registry, get_settings
│   │   └── tests/
│   │
│   └── web/                    # React + Vite + shadcn/ui
│       ├── package.json
│       ├── vite.config.ts
│       ├── src/
│       │   ├── main.tsx
│       │   ├── routes/
│       │   │   ├── home.tsx
│       │   │   └── read.tsx
│       │   ├── components/
│       │   │   ├── url-form.tsx
│       │   │   ├── job-status-card.tsx
│       │   │   ├── error-card.tsx
│       │   │   └── ui/          # shadcn generated components
│       │   ├── hooks/
│       │   │   └── use-job-events.ts
│       │   ├── lib/
│       │   │   └── api.ts       # typed fetch wrapper
│       │   └── types/
│       │       └── api.ts       # shared types (mirrors Pydantic — see §4.9)
│       └── public/
│           └── reader/          # symlink or copy of ../../web (the vanilla reader)
│
├── src/svr/                    # ← EXISTING, unchanged in this phase
│   ├── download/
│   │   ├── mha.py              # existing
│   │   └── mangakatana/        # NEW (§6.1) — download.py + browse.py
│   ├── detect/
│   ├── reader/                 # ← cli.py updated: new _WEB_DIR path (§6.3)
│   └── ...
│
# NOTE: the previous root-level web/ folder is MOVED into
# apps/web/public/reader/ — see §6.3.
#
├── data/
│   └── jobs/                   # runtime job storage (gitignored)
│
├── docs/
│   └── webapp-architecture.md  # this file
│
├── pyproject.toml              # root: svr package (unchanged)
└── Makefile                    # dev orchestration (see §6.2)
```

**Why not Turborepo/Nx:** two apps, one shared lib, two toolchains (Python + Node). A Makefile is enough; adding a JS-centric monorepo tool for a mostly-Python project buys nothing right now. Revisit if we add more Node packages.

**Why keep `src/svr/` where it is:** the existing pipeline works and has tests. Moving it to `packages/svr/` is churn with no benefit for this milestone. `apps/api` imports it via a path dependency in its `pyproject.toml`.

---

## 4. Backend — `apps/api` (FastAPI)

### 4.1 Endpoints

| Method | Path | Purpose | Success | Notable errors |
|---|---|---|---|---|
| `POST` | `/chapters` | Submit URL, get JobStatus | `202` fresh / `200` existing | `400 invalid_url` |
| `GET`  | `/jobs/{id}` | Poll status snapshot | `200 JobStatus` | `404` |
| `GET`  | `/jobs/{id}/events` | SSE status stream | `200 text/event-stream` | `404` |
| `GET`  | `/chapters/{id}/manifest` | Reader manifest | `200 Manifest` | `404`, `409 not_ready` |
| `GET`  | `/chapters/{id}/pages/{file}` | Page image | `200 image/*` | `404` |
| `GET`  | `/healthz` | Liveness (for dev) | `200 {status:"ok"}` | — |
| `GET`  | `/search` | Find MangaPlus series | `200 SearchResponse` | `503 source_unreachable`, `429` |
| `GET`  | `/titles/{titleId}/chapters` | MangaPlus chapter list | `200 TitleChaptersResponse` | `404`, `429` |
| `GET`  | `/search/katana` | Find MangaKatana series | `200 KatanaSearchResponse` | `503 source_unreachable`, `429` |
| `GET`  | `/titles/katana/{slug}/chapters` | MangaKatana chapter list | `200 KatanaTitleChaptersResponse` | `404`, `503`, `429` |
| `GET`  | `/catalog` | Pre-built series held in storage | `200 CatalogResponse` | `429` |

Deliberately omitted: delete-chapter, retry-endpoint. Retry is implicit: `POST /chapters` on a `failed` job triggers a rerun (see §4.9).

**Both sources are browsable.** The original design had MangaKatana arrive only as a pasted chapter URL; discovery is now behind the API for both, in two independent route pairs. MangaPlus is keyed by an integer `titleId` and answered from a cached title catalogue; MangaKatana is keyed by a string `slug` and scraped from the site's server-rendered HTML, since it publishes no API at all. They stay separate rather than merged because neither carries the other's metadata — the single field they share on purpose is `viewer_url`, which is what the client POSTs to `/chapters`, so the submit path is identical whichever group a chapter came from. Pasting a MangaKatana URL still works and always did.

### 4.2 Pydantic models

Lives in `apps/api/svr_api/schemas.py`. These are the wire contract — the frontend generates its TS types from these (see §5.6).

```python
from enum import Enum
from typing import Annotated, Literal
from pydantic import BaseModel, Field, HttpUrl

# ── Requests ─────────────────────────────────────────────────

class CreateChapterRequest(BaseModel):
    url: Annotated[HttpUrl, Field(description="MangaKatana chapter URL")]

# ── Job status ───────────────────────────────────────────────

class JobState(str, Enum):
    queued      = "queued"
    downloading = "downloading"
    detecting   = "detecting"
    ready       = "ready"
    failed      = "failed"

class JobProgress(BaseModel):
    current: int
    total:   int

class JobError(BaseModel):
    code: Literal[
        "invalid_url",          # 400 at submit
        "source_unreachable",   # network / DNS
        "chapter_not_found",    # 404 from mangakatana
        "download_failed",      # partial page failure
        "detect_failed",        # magi crash / OOM
        "interrupted",          # server restarted mid-job
        "internal",             # catch-all
    ]
    message: str

class ChapterMeta(BaseModel):
    series:     str
    chapter:    str            # "12" or "12.5" — always string
    title:      str | None = None
    page_count: int

class ModelInfo(BaseModel):
    """Which detector produced the manifest for this job. Captured at
    submit time so a cached job can be traced back to a specific model
    version even if we later upgrade."""
    name:     Literal["magi_v2"]           # add more as we support more
    revision: str                          # HF commit SHA if resolvable, else "unknown"
    device:   Literal["cuda", "mps", "cpu"]

class JobStatus(BaseModel):
    job_id:   str
    state:    JobState
    message:  str                          # always present, user-facing
    progress: JobProgress | None = None
    error:    JobError    | None = None
    chapter:  ChapterMeta | None = None
    source_url: str                        # original (post-normalize) URL

    # ── Metadata (§4.15) ────────────────────────────────────
    created_at:       datetime             # ISO 8601, set once at submit
    updated_at:       datetime             # bumped on every state/progress change
    finished_at:      datetime | None = None  # set when state becomes terminal
    model:            ModelInfo            # detector info
    pipeline_version: str                  # svr package version at run time

# ── Manifest (mirrors src/svr/reader/manifest.py) ─────────────

RevealClass = Literal[
    "speech_balloon", "narration_box", "thought_balloon", "text",
]

class TextBox(BaseModel):
    """One utterance the reader uncovers per click."""
    cls:       RevealClass
    xyxy:      tuple[float, float, float, float]
    bridge_to: int | None = None

class Panel(BaseModel):
    xyxy:  tuple[float, float, float, float]
    texts: list[TextBox]        # reading order; reveal units only

class Box(BaseModel):
    """Every raw detection, whatever its class."""
    cls:    str
    xyxy:   tuple[float, float, float, float]
    score:  float
    reveal: bool                # true iff it also appears in a Panel.texts

class Page(BaseModel):
    image:  str
    width:  int
    height: int
    panels: list[Panel]
    boxes:  list[Box]
    skip:   bool = False

class Manifest(BaseModel):
    chapter:    str
    pages_base: str            # absolute URL when served over API (§4.7)
    pages:      list[Page]
```

**Note on the ordered/unordered split:** only panels and the reveal units inside them carry a reading position. `Panel.texts` holds one entry per utterance — when a detector emits both a balloon shell and a tight box around its lettering, only the lettering survives (`svr.reader.manifest.reveal_boxes`). Everything else the detector saw (characters, faces, tails, sfx, consumed shells) has no reading position and lives only in `Page.boxes`, where the reader draws it as a static, per-class-toggleable overlay. `RevealClass` is the subset of `svr/core/schema.py`'s classes that can be revealed; keep both in sync with future class additions.

### 4.3 Job state machine

```
       ┌──────────┐   nobody waiting, at claim
POST → │  queued  │ ───────────────────────────► failed(abandoned)
       └────┬─────┘
            │  claimed by a worker
            ▼
       ┌─────────────┐   download fails
       │ downloading │ ──────────────► failed
       └────┬────────┘
            │  all pages saved
            ▼
       ┌───────────┐   detect fails
       │           │ ─────────────────────────► failed
       │           │
       │           │   nobody waiting, mid-run
       │ detecting │ ─────────────────────────► failed(abandoned)
       │           │
       │           │   re-submitted, or found at startup
       │           │ ◄───────────────────────── failed(abandoned)
       │           │   with a manifest           and failed(interrupted)
       └────┬──────┘   (§4.16, §4.17)
            │
            │  every batch detected
            ▼
       ┌───────┐
       │ ready │  ← terminal
       └───────┘
```

Two things about this that the original design did not have:

* **`failed` is no longer always terminal in practice.** It still is as a *state* — the SSE stream closes, `finished_at` is set — but a failure in `RETRYABLE_ERROR_CODES` (`abandoned`, `interrupted`) can be brought back to `detecting` by `registry.resume()`, keeping everything already panelled. Only a chapter that never published a manifest is rebuilt from scratch (§4.9, §4.17).
* **`detecting` does not imply "a worker is running this".** A chapter that handed its remaining batches back sits in `detecting` while its continuation waits in the queue with no owner. That is why the stale-job reaper has to be told what is queued (§4.11).

State transitions are the **only** thing that emits SSE events (see §4.7). Progress updates within a state (e.g. page 3/24 downloaded) also emit events, throttled.

#### 4.3a Progressive detection (batches)

`detecting` is by far the longest state, and treating it as one opaque
block meant nothing was readable until the last page was panelled. It is
now subdivided: the worker detects `SVR_DETECT_BATCH_SIZE` pages at a
time (default 5) and **republishes `manifest.json` after every batch**.

Consequences, all of which the rest of the doc depends on:

* **The chapter opens on the first batch, not on `ready`.** `JobStatus`
  carries `batches: {current, total}`; the frontend navigates to the
  reader as soon as `batches.current >= 1`. `ready` still means "every
  page panelled" and remains the terminal state — nothing about the
  state machine above changed.
* **A manifest names every page from the start.** The all-pending
  manifest goes up as soon as the download finishes, so the reader knows
  the chapter's real length immediately. Pages not yet detected carry
  `pending: true` with their true dimensions and no panels; the reader
  draws the page art blurred behind a spinner rather than treating a
  panel-less page as filler.
* **`GET /chapters/{id}/manifest` gates on publication, not on state**
  (§4.7). It serves an incomplete manifest with `Cache-Control:
  no-store`, since the reader re-fetches the same URL on a timer until
  `complete` flips to true. A `failed` job is still refused with 409 —
  its manifest can never complete, and that 409 is how the reader learns
  to stop polling.
* **The filler-page heuristic only closes at the end.** Back matter is
  detected from the chapter's last page, which is unknown mid-run, so
  `detect_filler_pages(..., closed=False)` suppresses that rule until
  every batch has landed.

### 4.4 Job registry

Combines in-memory (for SSE fan-out and hot reads) with on-disk (for cache hits and restart recovery).

> **The sketch below is the original design and has drifted.** `data_dir`
> became a `Storage` (local disk or Spaces); `get_or_create` split into
> `fetch`/`create` around a public `create_lock`; `load_from_disk` is
> `load_from_storage`, and it no longer blanket-fails every non-terminal
> job (§4.11) — it returns the resumable ones. The registry also tracks
> two things that are deliberately **not** on `JobStatus`, because they
> would each cost a durable write and an SSE broadcast per client
> request: `_last_interest` (presence, §4.16) and `_handoffs`
> (displacement budget, §4.17). Read `svr_api/jobs/registry.py` for the
> real surface.

```python
# jobs/registry.py — sketch
class JobRegistry:
    def __init__(self, data_dir: Path):
        self._data_dir = data_dir
        self._jobs: dict[str, JobStatus] = {}                 # hot cache
        self._subscribers: dict[str, list[asyncio.Queue]] = {} # SSE fan-out
        self._locks: dict[str, asyncio.Lock] = {}             # per-job write lock

    async def get_or_create(self, job_id: str, source_url: str) -> tuple[JobStatus, bool]:
        """Returns (status, is_new). is_new=False means cache hit / already running."""

    async def update(self, job_id: str, **changes) -> JobStatus:
        """Apply diff, atomic-write status.json, broadcast to SSE subscribers."""

    async def subscribe(self, job_id: str) -> AsyncIterator[JobStatus]:
        """Yields current status immediately, then every subsequent update
        until state is terminal, then closes."""

    def load_from_disk(self) -> None:
        """Called at startup. Marks any downloading/detecting job as
        failed(interrupted)."""
```

**Atomic writes:** write to `status.json.tmp`, `os.replace` to `status.json`. Never leaves a half-written file even on crash mid-write.

**Per-job lock:** prevents two concurrent updates (e.g. progress tick racing with terminal transition) from corrupting the in-memory state. `asyncio.Lock`, cheap.

**SSE broadcast:** on `update()`, push the new `JobStatus` to every subscriber queue for that job. Subscribers are `asyncio.Queue` instances; the SSE endpoint (§4.7) drains them.

### 4.5 Pipeline runner

> **Moved.** This now lives in `apps/worker/svr_worker/pipeline.py`. The stages are
> unchanged; progress is pushed to the API over HTTP instead of mutating a registry in
> the same process, and the single-slot semaphore is replaced by `SVR_WORKER_CONCURRENCY`.
>
> **And it can now stop early, or start in the middle.** `run_job` takes a
> `resume` flag: a continuation skips the download entirely and rebuilds
> its working directory from storage (`_restore_scratch`), deriving how
> far it got from the predictions already there. It also obeys the API's
> answer to each status report at two stage boundaries — after the
> download and after each detection batch — unwinding via
> `JobAbandonedError` or `JobHandedOffError` (§4.16, §4.17). Neither is a
> failure, so neither reports one. The per-page heartbeats deliberately
> ignore that answer: they fire from a detector thread, and raising there
> would land inside model code mid-forward-pass.


```python
# jobs/runner.py — sketch
_pipeline_slot = asyncio.Semaphore(1)

async def run_pipeline(job_id: str, source_url: str,
                       registry: JobRegistry, settings: Settings) -> None:
    job_dir = settings.data_dir / "jobs" / job_id
    try:
        # Queued → wait for slot (SSE sees a "waiting" message if slot is busy)
        await registry.update(job_id, state="queued",
                              message="Waiting for the previous chapter to finish…")
        async with _pipeline_slot:

            # ── 1. Download ──────────────────────────────────────────
            await registry.update(job_id, state="downloading",
                                  message="Fetching chapter from MangaKatana…")
            def on_page(i: int, total: int) -> None:
                asyncio.run_coroutine_threadsafe(
                    registry.update(job_id,
                        message=f"Downloading page {i} of {total}…",
                        progress=JobProgress(current=i, total=total)),
                    loop=asyncio.get_running_loop(),
                )
            chapter_meta = await asyncio.to_thread(
                svr.download.mangakatana.download_chapter,
                source_url, job_dir / "pages", on_progress=on_page,
            )
            await registry.update(job_id, chapter=chapter_meta)

            # ── 2. Detect (single blocking call, no per-page progress) ─
            await registry.update(job_id, state="detecting",
                                  message=f"Detecting panels and speech balloons "
                                          f"across {chapter_meta.page_count} pages…",
                                  progress=None)
            await asyncio.to_thread(_run_detect, job_dir, settings)

            # ── 3. Build manifest ────────────────────────────────────
            await asyncio.to_thread(_build_manifest, job_id, job_dir)

            await registry.update(job_id, state="ready",
                                  message="Ready!", progress=None)

    except InvalidUrlError as e:      # bubble up as 400 at endpoint layer
        raise
    except SourceUnreachableError as e:
        await registry.update(job_id, state="failed",
                              error=JobError(code="source_unreachable", message=str(e)),
                              message=str(e))
    # ... other typed exceptions ...
    except Exception as e:
        logger.exception("pipeline crashed", job_id=job_id)
        await registry.update(job_id, state="failed",
                              error=JobError(code="internal", message="Unexpected error."),
                              message="Something went wrong.")
```

**Why `asyncio.to_thread`:** all three pipeline stages are blocking (network I/O in `curl_cffi`, PyTorch inference, filesystem work). We don't want them to freeze the event loop and stall SSE writes to other clients.

**Why not multiprocessing:** the Magi model would have to be re-loaded per process. It's ~1 GB+ and takes seconds to load. Thread-based is fine because the GIL is released during PyTorch ops.

### 4.6 Model loading & performance

Magi v2 (`svr/detect/magi_v2.py`) lazy-loads on first `predict_pages` call. We want it loaded **once at startup** so the first job doesn't pay the load cost:

```python
# main.py
from contextlib import asynccontextmanager

@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    predictor = MagiV2Predictor(device=settings.device)
    # Warm the model without running inference
    await asyncio.to_thread(predictor._ensure_loaded)
    app.state.predictor = predictor
    yield
    # No teardown needed; process exit releases GPU memory
```

**Startup impact:** app takes 5–30s to be ready, depending on device. `GET /healthz` should return `200` only after `lifespan` completes. Frontend should be tolerant of `503` on cold start.

**Memory:** model + one chapter's images can be 2–4 GB. Single-slot semaphore is not just for scheduling fairness — it's a hard requirement to avoid OOM.

**Device selection:** driven by `SVR_DEVICE` env var, default `"auto"`. On the dev Mac this picks `mps`; on a server, `cuda`.

### 4.7 SSE implementation

```python
# routes/jobs.py — sketch
@router.get("/jobs/{job_id}/events")
async def job_events(job_id: str, registry: JobRegistry = Depends(get_registry)):
    if job_id not in registry:
        raise HTTPException(404)

    async def stream():
        async for status in registry.subscribe(job_id):
            yield {
                "event": "status",
                "id": str(status.tick),           # monotonic per-job counter
                "data": status.model_dump_json(),
            }
        # registry.subscribe() closes iterator on terminal state
    return EventSourceResponse(stream())         # from sse-starlette
```

**Library:** `sse-starlette`'s `EventSourceResponse` handles keep-alives, proper `Content-Type`, and `Last-Event-ID` echo. Battle-tested and small.

**Contract:**
- First event on connect is the current status (never miss a state).
- Subsequent events on every state change and every progress tick.
- Progress ticks throttled to ~2/sec inside `registry.update()` (drop mid-tick messages if a newer one has arrived).
- Server closes the connection cleanly on terminal state.
- `Last-Event-ID` allows resuming after a network blip — we replay by looking up the on-disk `status.json` (it's always the freshest).

**Wire example:**

```
event: status
id: 1
data: {"job_id":"a1b2…","state":"downloading","message":"Downloading page 3 of 24…","progress":{"current":3,"total":24},"source_url":"…"}
```

### 4.8 Filesystem layout per job

> **Moved to object storage.** The layout below is preserved as *keys* under
> `svr_api.storage.Storage` (see `svr_api/jobs/keys.py`), not as files on the API's disk.
> The worker keeps a disposable scratch directory while a job runs.


```
data/jobs/{jobId}/
├── status.json      # persisted JobStatus (includes all metadata from §4.15)
├── error.log        # full traceback if state=failed; absent otherwise
├── pages/           # downloaded originals
│   ├── 001.webp
│   ├── 002.jpg
│   └── ...
├── preds/           # magi outputs (kept for debugging)
│   ├── 001.json
│   └── ...
└── manifest.json    # served at /chapters/{id}/manifest with pages_base rewritten
```

**Served manifest ≠ on-disk manifest.** The pipeline writes `manifest.json` with `pages_base: "pages"` (relative) so it stays compatible with `svr-reader serve`. The API rewrites `pages_base` to the absolute URL `/chapters/{jobId}/pages` on read, so the iframe can find images regardless of where the reader HTML is hosted.

**Why keep `preds/`:** if we later add "re-detect with different postprocess knobs," we already have the raw magi output. Also useful for debugging bad manifests.

### 4.9 Cache / dedupe semantics

Cache key = deterministic hash of the normalized URL:

```python
def normalize_url(raw: str) -> str:
    u = urlparse(raw.strip())
    if u.scheme not in {"http", "https"}:
        raise InvalidUrlError("Not an http(s) URL")
    if u.hostname not in ALLOWED_HOSTS:                     # {"mangakatana.com", "www.mangakatana.com"}
        raise InvalidUrlError(f"Host not supported: {u.hostname}")
    # canonicalize: strip fragment/query, lowercase host, no trailing slash
    return urlunparse(("https", u.hostname.lower(), u.path.rstrip("/"), "", "", ""))

def job_id_for(url: str) -> str:
    return hashlib.sha1(normalize_url(url).encode()).hexdigest()[:16]
```

`POST /chapters` behaviour:

| On-disk state          | Response code | Behaviour                                    |
|------------------------|---------------|----------------------------------------------|
| folder does not exist  | `202`         | Create, enqueue, return JobStatus(queued)    |
| `state=ready`          | `200`         | Return existing JobStatus (cache hit)        |
| `state=downloading`    | `200`         | Return existing JobStatus (join in-flight)   |
| `state=detecting`      | `200`         | Return existing JobStatus (join in-flight)   |
| `state=queued`         | `200`         | Return existing JobStatus (join in-flight)   |
| `state=failed`         | `200`         | Return existing JobStatus **as-is, no rerun**. Full `error.code` + `error.message` + server logs remain available. |

The frontend can distinguish "fresh" from "reused" purely from the response code, but doesn't have to — the same SSE subscription works either way.

**No auto-retry policy.** A failed job stays failed forever until its folder is manually deleted (`rm -rf data/jobs/{jobId}`). Rationale: the user asked for full visibility into what went wrong, and silent re-runs would mask flaky detector behaviour or bad chapter URLs. A DELETE endpoint / retry button can be added later once we understand the real failure modes.

**Exception: failures that reached no verdict.** `RETRYABLE_ERROR_CODES` in `svr_api/schemas.py` lists the codes where nothing was ever *decided* about the chapter — the worker died holding the claim (`interrupted`, §4.11), or the job was dropped because nobody was waiting for it (`abandoned`, §4.16). Re-submitting one of those discards the job and rebuilds it (`202`) rather than replaying the cached failure. The reasoning above does not apply to them: there is no diagnosis to preserve, and since the error card offers no retry, caching them would leave the chapter permanently unopenable.

**Concurrency at the create step:** wrap the folder-existence check + folder creation in a global `asyncio.Lock`. The critical section is short (a `Path.exists` and `mkdir`), so contention is a non-issue.

### 4.10 URL validation

Two layers:

1. **Pydantic layer** (in `CreateChapterRequest`): `HttpUrl` catches malformed URLs at request parse time (`400`).
2. **Domain layer** (in `normalize_url` inside the runner): host allowlist + path shape check.

MangaKatana chapter URLs follow the pattern:
```
https://mangakatana.com/manga/{series-slug}/c{chapter-number}
```
Reference URL (My Hero Academia ch. 1): `https://mangakatana.com/manga/boku-no-hero-academia.551/c1`

Observations from the sample:
- The slug can contain dots and digits (`boku-no-hero-academia.551`) — likely `{name}.{internal-id}`.
- Chapter segment starts with `c` followed by an integer, optionally decimal (`c1.5`) or version-suffixed (`c1v2`).

Validator:

```python
_CHAPTER_PATH_RE = re.compile(
    r"^/manga/[a-z0-9._-]+/c[0-9]+(\.[0-9]+)?(v[0-9]+)?/?$"
)

def _validate_mangakatana_path(path: str) -> None:
    if not _CHAPTER_PATH_RE.match(path):
        raise InvalidUrlError("URL is not a MangaKatana chapter page")
```

If the check is wrong we get honest `400`s (fast to fix) instead of confusing download failures. Trade-off vs. accepting anything on `mangakatana.com`: the up-front check gives a much better UX at the cost of some rigidity. If we start seeing false negatives with real chapter URLs, loosen or drop the regex.

Since MangaKatana became browsable (§4.1), most of these URLs are no longer pasted — `GET /titles/katana/{slug}/chapters` hands them back verbatim from the site's own hrefs, which is exactly the shape this regex accepts. That makes the validator a check on pasted input rather than the only gate, and gives it a second job: a browse result the regex would refuse is a signal the site changed its URL shape, so the scraper drops such links rather than listing chapters that could never be submitted.

### 4.11 Restart recovery

On `lifespan` startup, `registry.load_from_storage()`:

1. Walks every `jobs/*/status.json` in storage.
2. Loads each into memory.
3. For a job in a non-terminal state (`queued`, `downloading`, `detecting`), branches on whether it published a manifest:
   * **It did** — the pages and at least one batch of predictions are durable. The job keeps its state and is returned to the caller, which puts it back on the queue as a continuation (§4.17). `_last_interest` is seeded so a chapter nobody comes back to is dropped on the normal §4.16 schedule instead of panelling itself for an empty room.
   * **It did not** — nothing to resume from, so it is mutated to `failed(interrupted)` and written back, as before.
4. Partial `pages/` / `preds/` are left in place either way. For a resumable job they are the *input* to the continuation, not litter.

**The original rationale was the opposite, and it was right at the time.** It read: *"resuming a partial job is fragile (mangakatana might have rotated URLs, magi crashed for a reason). Failing fast lets the user retry."* That held while a partial job meant a half-finished download of unknown integrity. Two things changed it:

* Progressive detection (§4.3a) made "partial" a well-defined prefix rather than an unknown state. Batches complete in order and their predictions are uploaded *before* the batch is announced, so what is in storage is always a consistent prefix, and `_completed_batches` can read the resume point straight off it. Nothing is inferred.
* Hand-offs (§4.17) made a mid-life queued job normal rather than exceptional. Failing fast now means a redeploy kills a chapter someone is actively reading, along with every batch already panelled.

The old worry has not disappeared, it has just moved: a job that *crashed* (`detect_failed`, `download_failed`) is still terminal and still never auto-retried (§4.9). Only failures where nothing was ever decided about the chapter are resumable.

### 4.12 Error taxonomy

All errors that reach the user go through one of these paths:

- **`400 invalid_url`** at `POST /chapters`: URL fails Pydantic or `normalize_url` validation. Rendered inline under the input field.
- **`404` at any GET**: unknown `job_id`. Only reachable via a stale bookmark or a bug.
- **`409 not_ready` at manifest GET**: job exists but isn't `ready` yet. Response body is the current `JobStatus`. Frontend can re-subscribe to SSE.
- **`JobError` inside a terminal `failed` JobStatus**: pipeline errors. Rendered in `<ErrorCard>` with the `message` and a "Retry" button that just re-POSTs the URL.

Not every code is a pipeline error. `interrupted` (§4.11) and `abandoned` (§4.16) are the system giving up on a job rather than a verdict about the chapter, which is why they are in `RETRYABLE_ERROR_CODES` and re-submitting rebuilds. `abandoned` is nearly unreachable in the UI by construction — the job is dropped precisely because nobody was still watching — and shows up only for a backgrounded tab that reconnects after the fact, so its copy stays calm rather than error-shaped.

No uncaught 500s should be user-visible. Pipeline exceptions are caught inside `run_pipeline`, converted to `failed` state, and streamed as SSE.

### 4.13 Configuration

`pydantic-settings` reads from env vars (defaults for local dev):

```python
class Settings(BaseSettings):
    data_dir:       Path = Path("data")
    device:         Literal["auto","cuda","mps","cpu"] = "auto"
    allowed_hosts:  frozenset[str] = frozenset({"mangakatana.com", "www.mangakatana.com"})
    upsample:       float = 1.0          # passed to MagiV2Predictor
    sse_tick_hz:    float = 2.0          # progress-event throttle
    cors_origins:   list[str] = ["http://localhost:5173"]  # dev only; prod is same-origin
    model_config = SettingsConfigDict(env_prefix="SVR_", env_file=".env")
```

**Committed `apps/api/.env.example`** lists every variable with the default value and a one-line explanation. Actual `.env` is git-ignored.

### 4.14 Logging & observability

- `structlog` (or stdlib `logging` with a JSON formatter) for structured logs.
- Every log line includes `job_id` where relevant, bound via context.
- Log a line on every state transition and every pipeline exception (with full stack + any stderr from underlying tools).
- Uvicorn access logs stay on for dev, off for prod.
- **On `failed` state**, the raw exception (`repr(e)` + `traceback.format_exc()`) is written to `data/jobs/{jobId}/error.log` alongside `status.json`. `JobError.message` is the user-safe summary; the full log is what an operator inspects. This is our answer to "print any log/error the model returns" — errors are preserved on disk, not just in the process's stdout.
- No metrics/tracing in phase 1. If we deploy remotely, add Prometheus counters for `jobs_started_total{state=…}` and a histogram for stage durations.

### 4.15 Job metadata

Every job carries the fields declared in `JobStatus` (see §4.2):

| Field              | Written when                       | Purpose                                          |
|--------------------|------------------------------------|--------------------------------------------------|
| `created_at`       | at `POST /chapters` (first time)   | Cache age; useful for future GC and diagnostics  |
| `updated_at`       | every `registry.update()` call     | Detect stuck jobs; sanity-check SSE freshness    |
| `finished_at`      | on transition to `ready`/`failed`  | Compute stage durations after the fact           |
| `model.name`       | at submit                          | Which detector was used                          |
| `model.revision`   | at submit                          | HF commit SHA if the model exposes it, else `"unknown"`. Lets us detect stale cache after a model bump. |
| `model.device`     | at submit                          | Debug perf differences between runs              |
| `pipeline_version` | at submit                          | `importlib.metadata.version("svr")` — bump the `svr` package version whenever the manifest schema or postprocessing changes |
| `source_url`       | at submit                          | Auditable — a cached job can always be traced back to the original paste |

Everything above is persisted in `status.json` — no separate metadata file, since `JobStatus` already covers it. On cache hit, the frontend gets all this back in the POST response and can display "cached from 2 days ago (magi_v2 @ ab12cd3)" if it wants to.

### 4.16 Dropping jobs nobody is waiting for

A chapter costs minutes of the worker's only CPU. Opening one and closing it again used to cost the full chapter anyway, so a few abandoned chapters were enough to queue a real reader minutes behind work nobody wanted. Both halves of the fix key on one question: is a client still asking about this job?

**The interest signal.** The registry keeps `_last_interest[job_id]`, a monotonic timestamp bumped by the requests a live client already makes:

| Touch | When |
|---|---|
| `registry.create()` | at submit |
| `GET /jobs/{id}` | reader mount, via `recordChapterView` |
| `GET /jobs/{id}/events` | opening an SSE stream |
| SSE `subscribe()`'s `finally` | that stream closing |
| `GET /chapters/{id}/manifest` | the reader's poll, every 2.5s while incomplete |
| `GET /chapters/{id}/pages/{f}` | every page turn |

It is deliberately **not** a `JobStatus` field — routing a 2.5s poll through `registry.update()` would mean a Spaces PUT and an SSE broadcast per poll per reader.

Page fetches count because they happen *throughout* detection, not only after it: `_do_detect` awaits the page upload before publishing the **first** manifest, precisely so a client that opens the chapter can fetch images immediately. Every page is therefore fetchable from the moment the chapter opens, and someone turning pages through a half-panelled chapter is the ordinary case rather than a finished one.

A **live SSE subscriber is presence in its own right**, whatever the timestamp says: the connection is held open for the whole wait, so a client parked on a stream touches nothing after subscribing and may legitimately wait out a deep queue. Only once that stream closes does the idle clock mean anything — which is why `subscribe()` touches on the way out too.

**Both pages that can be watching a job hold a stream.** The status card does (`job-status-card.tsx`), and so does the reader (`read.tsx`), which subscribes for the connection rather than the payload. Without the second one, a chapter being read while it fills in has only the iframe's 2.5s `setTimeout` speaking for it, and browsers throttle background-tab timers to roughly once a minute and stop them entirely in a frozen tab — so a reader that switched tabs could have its chapter dropped out from under it. An open connection needs no timer to keep ticking. `useJobEvents` closes the stream on a terminal state because an `EventSource` cannot distinguish a deliberate server close from a dropped connection and would otherwise reconnect every few seconds for the life of the tab.

Two moments act on it, both against `SVR_JOB_ABANDONED_SECONDS` (45s):

| Moment | Where | Effect |
|---|---|---|
| Queued, not yet claimed | `GET /internal/jobs/next` | Skipped and failed as `abandoned`; the claim loop moves to the next job on a shared deadline |
| Claimed and running | `POST /internal/jobs/{id}/status` | The response carries the drop verdict; the worker unwinds at its next stage boundary |

The second is the only way to reach a *running* job: workers have no ingress (§2), so there is nowhere to push a cancellation to and the status response is the whole channel. `svr_worker.pipeline` checks it after the download and after each detection batch, raising `JobAbandonedError` to unwind without reporting `ready`. Granularity is therefore one batch, and the check costs nothing extra on the wire. Per-page heartbeats deliberately ignore their answer — those fire from a detector thread, and raising there would propagate into model code mid-forward-pass.

Once a job carries `abandoned`, further worker pushes are answered with the same verdict rather than applied, so in-flight heartbeats cannot mutate a terminal job and a late `ready` cannot resurrect a half-detected chapter. That guard is scoped to `abandoned` on purpose: a job the reaper gave up on as `interrupted` (§4.11) whose worker turns out to be alive should still be allowed to finish.

The skip is self-targeting. A job can only go idle by waiting longer than the threshold, which only happens when the queue is already deep — on an idle system nothing changes.

**Coming back is not the same as starting over.** A dropped chapter that published a manifest keeps everything it produced; re-submitting resumes it (§4.17) instead of rebuilding. Only a chapter that never published is discarded, because there is nothing to resume from.

### 4.17 Two lanes: first batches outrank the rest

What a reader waits for is the *first* detection batch — the chapter opens on it and fills in underneath them afterwards (§4.5). So the scarce resource is first batches, not chapters, and running one chapter to completion before starting the next is the wrong order: a second reader arriving mid-chapter waits out every remaining batch of the first before their own chapter even opens.

`InMemoryQueue` therefore has two lanes and `claim` drains `fresh` before `continuations`. Both share one condition variable, so a waiter parked on an empty queue wakes for work in either and decides which to take when it wakes.

**When a hand-off happens.** On a batch-boundary report, `POST /internal/jobs/{id}/status` answers `hand_off` (§4.16) if all of the following hold:

- the report is a genuine batch boundary — `JobStatusUpdate.is_batch_boundary()`, which requires an explicitly-sent counter and *no* state transition. A mid-batch heartbeat leaves the stored counter showing the last completed batch, and a resumed chapter opens its phase by announcing the batches it inherited; both would otherwise read as "I just finished one";
- it was not the last batch, since `ready` is what comes next;
- **`queue.fresh_depth() > 0`.** A hand-off costs the next worker a scratch rebuild, so it has to buy something. Gating on real waiting work is what keeps an uncontended chapter from paying for nothing;
- the job is under `SVR_MAX_HANDOFFS_PER_JOB`. Without a cap, a steady arrival of fresh work displaces one chapter forever and it sits half-panelled under a reader who is still there.

**Resuming.** A continuation carries `QueuedJob.resume=True` and nothing else — no cursor. The worker rebuilds its scratch from storage (`_restore_scratch`) and derives what is left by counting the leading batches whose predictions are already on disk. Batches run in order and a batch's predictions are uploaded *before* it is announced, so what is present is always a prefix; a half-written batch is redone whole, or the pages it never reached would stay pending forever. That makes a continuation idempotent and safe to run twice.

Both `pages` and `preds` come back. Restoring pages alone would rebuild the manifest with every earlier batch marked pending and walk the reader back to the start of the chapter they are in the middle of.

Re-fetching rather than keeping scratch alive across the hand-off is what lets *any* worker take *any* continuation, which is also the property a second `ml-worker` instance would need. It costs seconds against a batch that costs tens of them, and only when a hand-off actually happened.

**What this breaks, and the fix.** §4.11's reaper assumes `detecting` implies "owned by a live worker". A handed-off chapter is `detecting` with no owner and nothing reporting until its continuation is claimed. `reap_stale` therefore takes the queue's `pending_ids()` and skips them; without it, the reaper fails chapters readers are happily part-way through.

**Storage is the durable record, so three other paths reuse this.** Once a continuation can reconstruct itself from a manifest plus whatever predictions exist, "resume" stops being specific to hand-offs:

| Event | Old behaviour | Now |
|---|---|---|
| Reader returns to a dropped chapter | `delete_prefix` + rebuild from page one | re-queued as a continuation |
| API restart with a job in flight | `failed(interrupted)` (§4.11) | re-queued if it published a manifest |
| Hand-off | — | re-queued |

The first mattered more than it looks. `_discard_job` is a network round-trip per object and it runs inside `registry.create_lock`, so rebuilding a real chapter held the global submit lock for **11 seconds**, serialising every other user's submission behind it — measured, not estimated. Resuming skips the delete entirely.

The second means a redeploy no longer kills a chapter someone is reading. `load_from_storage` returns the resumable jobs and the lifespan re-queues them; only a job that never published is still downgraded. It seeds `_last_interest` for what it re-queues, so a chapter nobody comes back to is dropped on the normal §4.16 schedule instead of panelling itself for an empty room.

`resume()` clears the error, restores `detecting`, and resets the hand-off budget — that budget bounds how often one *reading session* is displaced, and a return is a new one.

---

## 5. Frontend — `apps/web` (React + Vite)

### 5.1 Stack

| Layer         | Choice                       | Why |
|---------------|------------------------------|-----|
| Bundler       | Vite                         | Fast, matches user request |
| Framework     | React 18 + TypeScript        | Matches request |
| Routing       | React Router (data routers)  | Two routes, keep it minimal |
| Styling       | Tailwind CSS                 | Matches request |
| Components    | shadcn/ui (on Radix)         | Matches request |
| Icons         | lucide-react                 | shadcn default |
| State         | Local + `useSyncExternalStore` for SSE | No global store needed |
| Fetch         | Native `fetch` + a thin `api.ts` wrapper | No react-query in phase 1 (SSE handles the "polling" case) |
| Package mgr   | Bun                          | Consistent with user's other work |

### 5.2 Routes

Only two, defined declaratively:

```tsx
const router = createBrowserRouter([
  { path: "/",              element: <HomePage /> },
  { path: "/read/:jobId",   element: <ReaderPage />, loader: manifestLoader },
]);
```

- `/` — logo, URL input, status card when a job is running.
- `/read/:jobId` — mounts the existing reader in an iframe (§5.5).

### 5.3 Home page state machine

Mirrors the backend state machine, driven by SSE:

```
idle
  │  user submits URL
  ▼
submitting             ← POST /chapters
  │
  ├─ 400  ──►  idle + inline error under input
  │
  └─ 200/202 ──►  running (has jobId)
                    │
                    │  SSE stream open, status card visible, input disabled
                    │
                    ├─ state=ready   ──►  navigate("/read/:jobId")
                    │
                    └─ state=failed  ──►  error card (terminal, no retry button)
```

**No in-app retry.** Per §4.9, the frontend does not offer a retry button. The error card renders `error.code` + `error.message` and hints that the operator should check `data/jobs/{jobId}/error.log`. If the user pastes the same URL again in the input field, they'll immediately get the cached failed status back — same result, no wasted GPU time.

### 5.4 Home page component tree

```
<HomePage>
  <Header>                           // logo top-left, static
  <main className="grid place-items-center">
    <div className="w-full max-w-2xl space-y-6">
      <Hero />                       // title + one-line description
      <UrlForm
        disabled={phase === "running"}
        onSubmit={submit}
        error={inlineError}
      />
      {phase === "running" && (
        <JobStatusCard
          jobId={jobId}
          onReady={(id) => navigate(`/read/${id}`)}
          onFailed={(err) => setPhase({ kind: "error", err })}
        />
      )}
      {phase.kind === "error" && (
        <ErrorCard error={phase.err} jobId={jobId} />
        // no retry button — see §4.9 / §5.3
      )}
    </div>
  </main>
</HomePage>
```

### 5.5 JobStatusCard design

Three tiers of feedback in one card:

```
┌────────────────────────────────────────────────┐
│ ⟳  Downloading page 7 of 24…                   │  ← status.message (server-owned)
│    ▓▓▓▓▓▓▓▓░░░░░░░░░░░░░░░░ 7/24               │  ← progress bar (from status.progress)
│                                                │
│    ✓ Fetching chapter                          │  ← stage breadcrumb
│    ⟳ Downloading pages                         │
│    ○ Detecting panels                          │
└────────────────────────────────────────────────┘
```

- **Message line**: `status.message`. The server owns the wording — the frontend never composes strings from state codes.
- **Progress bar**: only rendered when `status.progress` is present. Uses shadcn `<Progress>`.
- **Stage breadcrumb**: hardcoded ordered list `[downloading, detecting, ready]`. Icon by current `state`: past = `✓`, current = spinner, future = empty circle.

**Cache-hit UX:** if `POST` returns `200` with `state=ready`, we can skip rendering the card entirely and navigate immediately. Small quality-of-life win.

### 5.6 SSE hook (`use-job-events.ts`)

```tsx
export function useJobEvents(jobId: string | null): JobStatus | null {
  const [status, setStatus] = useState<JobStatus | null>(null);
  useEffect(() => {
    if (!jobId) return;
    const es = new EventSource(`/jobs/${jobId}/events`);
    es.addEventListener("status", (e) => {
      setStatus(JSON.parse((e as MessageEvent).data));
    });
    es.onerror = () => {
      // Browser auto-reconnects with Last-Event-ID.
      // We only close explicitly on terminal state (see below).
    };
    return () => es.close();
  }, [jobId]);

  // Close the EventSource once we hit a terminal state to free the connection.
  useEffect(() => {
    if (status?.state === "ready" || status?.state === "failed") {
      // The effect above will re-run on unmount; nothing else to do here.
    }
  }, [status?.state]);

  return status;
}
```

**Types:** generated from the FastAPI OpenAPI schema via `openapi-typescript`, run as a `bun run codegen` step. Guarantees the frontend and backend never drift.

### 5.7 Reader integration — iframe strategy

The existing `web/reader.js` already reads `?manifest=<url>` from the querystring (`reader.js:29`). This means we don't need to port it to React — we mount it as an iframe:

```tsx
// routes/read.tsx
export function ReaderPage() {
  const { jobId } = useParams();
  const src = `/reader/reader.html?manifest=${encodeURIComponent(
    `/chapters/${jobId}/manifest`
  )}`;
  return (
    <iframe
      src={src}
      title="Reader"
      className="fixed inset-0 h-full w-full border-0"
      allow="fullscreen"
    />
  );
}
```

**Serving the reader assets** from `apps/web`: the vanilla reader files live at `apps/web/public/reader/{reader.html,reader.css,reader.js}` — moved from the old root-level `web/` folder. Because Vite serves `public/` verbatim, `/reader/reader.html` is available in both dev and prod. Single source of truth, no symlink to maintain.

**Manifest `pages_base` gotcha:** the reader constructs image URLs as `${pages_base}/${page.image}` (`reader.js:71`). Since `pages_base` is relative to `reader.html`'s origin, and the reader is served from `/reader/…` but images live at `/chapters/{id}/pages/…`, the API **must** rewrite `pages_base` to the absolute path when serving the manifest. This is a load-bearing detail; without it the reader loads blank images.

**Trade-offs of the iframe:**
- ✅ Zero port work; reader keeps evolving as vanilla JS.
- ✅ No React state pollution — keyboard handlers, resize listeners, etc. all scoped to the iframe.
- ⚠️ No shared header/nav between home shell and reader. That's actually fine for our UX — the reader is meant to be immersive.
- ⚠️ Can't easily overlay React UI (settings modal, back button) on the reader. Solution when needed: post-message contract, or eventual React port. Not needed for phase 1.

### 5.8 Dev proxy

`vite.config.ts` proxies API paths to `http://localhost:8000`:

```ts
export default defineConfig({
  server: {
    proxy: {
      "/chapters": "http://localhost:8000",
      "/jobs":     "http://localhost:8000",
    },
  },
});
```

This keeps the frontend origin-relative (`fetch("/chapters", …)`) and avoids CORS in dev. In prod they're on the same origin behind a reverse proxy.

---

## 6. Required new code in `svr`

### 6.1 MangaKatana connector (`svr/download/mangakatana/`)

Genuinely new — the existing `svr/download/mha.py` is for a different site. The
package splits into `download.py` (chapter download, below) and `browse.py`
(search + book-page scrapers behind the `/search/katana` and
`/titles/katana/{slug}/chapters` routes). One browse-side contract worth knowing:
the source's search page names no author, so `/search/katana` returns instantly
with empty `author` fields and the server fills the top results' authors into its
cache a few seconds later from the site's search-suggestion endpoint — clients
that want them refetch the same query once or twice (the webapp does exactly
that). Download contract:

```python
def download_chapter(
    url: str,
    out_dir: Path,
    *,
    on_progress: Callable[[int, int], None] | None = None,
) -> ChapterMeta:
    """Download every page from a MangaKatana chapter URL.

    Args:
        url: normalized chapter URL (validated upstream).
        out_dir: destination for image files (created if missing).
        on_progress: called after each page save with (i, total), 1-indexed.

    Returns:
        ChapterMeta with series, chapter, title (if scrapable), page_count.

    Raises:
        SourceUnreachableError, ChapterNotFoundError, DownloadFailedError.
    """
```

Implementation notes:
- Reuse `curl_cffi` with Chrome impersonation — MangaKatana is likely also behind Cloudflare.
- Scrape page image URLs from the chapter HTML. Pattern needs verification (see §7).
- Zero-padded filenames matching the pattern the existing pipeline expects (`001.webp` etc.).
- Extract series/chapter/title from the page for `ChapterMeta`.

**Typed exceptions**, not generic `RuntimeError`s — the runner maps them 1:1 to `JobError.code`.

### 6.2 Progress callback on download

Adds a single `on_progress` parameter, called from the download loop. Non-breaking: default `None` preserves current behaviour. No progress callback for detect (Magi runs atomically).

### 6.3 Reader move + `svr-reader serve` CLI update

The root-level `web/` folder is **moved** to `apps/web/public/reader/`. No content changes to `reader.{html,css,js}` — just relocation.

Knock-on: `src/svr/reader/cli.py:14` currently resolves `_WEB_DIR` as `Path(__file__).parent.parent.parent.parent / "web"`. That path breaks after the move. Update it to point at the new location:

```python
# src/svr/reader/cli.py
_REPO_ROOT = Path(__file__).resolve().parent.parent.parent.parent
_WEB_DIR = _REPO_ROOT / "apps" / "web" / "public" / "reader"
```

`svr-reader serve` still works as a standalone dev tool for the vanilla reader (no API needed) — useful when iterating on `reader.js` in isolation.

---

## 7. Resolved decisions

Locked-in answers to the questions raised during design. Recorded here so this doc is a self-contained record.

| # | Question | Decision |
|---|----------|----------|
| 1 | MangaKatana URL pattern | Reference URL: `https://mangakatana.com/manga/boku-no-hero-academia.551/c1`. Regex in §4.10 updated accordingly. |
| 2 | Monorepo tooling | Makefile only. No Turbo / Bun scripts / Nx. |
| 3 | `.env.example` | Committed at `apps/api/.env.example`. Real `.env` git-ignored. |
| 4 | Reader location | **Moved** from root `web/` to `apps/web/public/reader/`. `svr-reader serve` CLI updated accordingly (§6.3). |
| 5 | Model warm-up | ~~Loaded in FastAPI `lifespan`~~ — **moved**. The worker warms it at its own startup (`SVR_WARM_MODEL`); the API loads no model at all. |
| 6 | CORS | Same-origin deployment. CORS config exists only for the Vite dev server (§4.13). Still true: in production `web` and `api` sit behind one hostname. |
| 7 | Job GC | **Still not implemented, now a deliberate decision.** Measured: ~10 MB/chapter against 250 GiB included storage (~27k chapters), and one worker is too slow to fill it. When added, it must call `registry.evict()` as well as deleting objects, or the API keeps serving `ready` for chapters that no longer exist. |
| — | Auto-retry on failed | **Never for a verdict** — a chapter that could not be fetched or panelled stays failed, with the full error in `error.log`. **Amended** for failures where nothing was ever decided: `abandoned` and `interrupted` are in `RETRYABLE_ERROR_CODES`, and re-submitting resumes (or rebuilds) rather than replaying the cached failure. See §4.9 / §4.16 / §4.17. |
| — | Whose CPU is it | **The reader's, while they are there.** Presence is a held-open SSE connection plus the requests a live client already makes. A job nobody is waiting for is skipped at claim or preempted mid-run (§4.16). Erring high on the threshold is deliberate: too high wastes a batch of one worker slot, too low takes a chapter from someone who never left. |
| — | Unit of scheduling | **The first detection batch, not the chapter.** A chapter opens on batch one and fills in underneath the reader, so a fresh submission outranks the remaining batches of one already being read. Two lanes, and a hand-off only when fresh work is actually waiting to justify the scratch rebuild it costs (§4.17). |
| — | Model isolation | ~~In-thread via `asyncio.to_thread`~~ — **done**. The detector runs in `apps/worker`, a separately deployable component; the API never imports torch. |

---

## 8. Delivery order (once approved)

Suggested implementation sequence, each step independently testable:

0. **Reader move + CLI patch** — relocate `web/` → `apps/web/public/reader/`, update `svr-reader serve` `_WEB_DIR`, verify `svr-reader serve` still works standalone. Small, isolated, unblocks the frontend work later.
1. **`svr.download.mangakatana`** with `on_progress` — CLI + unit tests against a fixture HTML pulled from the reference URL.
2. **Bootstrap `apps/api`** — FastAPI skeleton, config, `/healthz`, model warm-up in lifespan.
3. **JobRegistry + on-disk state** — pure, unit-testable, no HTTP yet.
4. **Pipeline runner + `POST /chapters` + `GET /jobs/{id}`** — end-to-end without SSE. Test with `curl` + polling.
5. **SSE** — add `/jobs/{id}/events`, wire up fan-out.
6. **Static file endpoints** — `/chapters/{id}/manifest` (with `pages_base` rewrite) and `/chapters/{id}/pages/*`.
7. **Bootstrap `apps/web`** — Vite + Tailwind + shadcn init, home page skeleton, dev proxy.
8. **`UrlForm` + `POST /chapters` call** — no SSE yet, poll `/jobs/{id}` for the first pass.
9. **`useJobEvents` + `JobStatusCard`** — replace polling with SSE.
10. **`ReaderPage` iframe + symlink** — end-to-end paste-to-read demo.
11. **Error paths + retry** — `ErrorCard`, retry POST, restart-interrupted jobs on server boot.
12. **Codegen for TS types** — `openapi-typescript` run on demand.
