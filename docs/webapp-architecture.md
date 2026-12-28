# Smart Vanga Reader — Web App Architecture Plan

**Status:** Implemented, then superseded in part by the deployment work, and
again on 2026-08-27 by the pivot to user-supplied content (§7). The design
below is what was built for the single-machine phase. Where it and reality now
differ, the differences are called out inline and the authority is
`docs/deployment.md`. Nothing here is aspirational: the callouts mark what
*changed*, not what is planned. The sections the pivot retired (§4.10, §6.1)
now open with a retirement note instead of being deleted, because the argument
behind each was sound for what Vanga was at the time and is worth not having to
rediscover.
**Scope:** Design of the browser-facing web application that wraps the `svr` pipeline (`detect` → `reader manifest`) so a chapter can be read with panel-aware rendering as soon as its first pages are analysed. This line used to end "so users can paste a MangaKatana chapter URL and read it immediately"; the ingestion half of that is retired, and what replaces it is a negotiation followed by an upload from the browser (§4.1).

---

## 1. Goals & non-goals

### Goals

- Single-page web app: submit a chapter, watch a live progress card, then read it in the existing panel-aware reader. Until 2026-08-27 this goal read "paste a MangaKatana chapter URL". The *shape* of the flow survived the pivot; where the pages come from did not.
- Reuse the existing Python `svr` pipeline as-is (`svr.detect.magi_v2`, `svr.reader.manifest`). The pipeline's first stage is no longer part of `svr` at all: `svr.download` is deleted outright, and what replaces it is an *assembly* stage local to the worker that reads the browser's uploads and the prediction cache out of storage (§6.1, §4.5). The package survived the connectors' deletion by one increment, holding `fetch.py`'s paced concurrent image fetching and `base.py`'s typed `SourceError` hierarchy; both went when assembly landed, because the last caller of the error ladder went with them and there is no remote host left to pace. The discipline behind `SourceError` is still the right one and is recorded in §6.1 — a stage that can fail in distinguishable ways should raise named exceptions the runner maps onto `JobError.code` rather than parsing strings. Assembly has exactly one such failure so far (`MissingPagesError`), so it defines it locally.
- Reuse the existing `web/reader.{html,css,js}` viewer with **no port**, mounted via `<iframe>`.
- Deterministic job IDs so submitting the same chapter twice is a cache hit. The ID is a content hash of the chapter's ordered pages (§4.9), so the dedupe works across users and across differently-packed archives of the same pages.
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
                     │     /              — shelf, or first   │
                     │                      run (§5.2)        │
                     │     /library       — shelf + folders   │
                     │     /library/:src/:series — one series │
                     │     /read/:jobId   — <iframe> reader   │
                     │                                        │
                     │   holds the pages: unpacks the archive │
                     │   and hashes each page (§4.9), keeps   │
                     │   them in IndexedDB, and hands them to │
                     │   the reader as blob URLs (§5.9)       │
                     │                                        │
                     │   holds the library: which folders are │
                     │   connected, what is on them, their    │
                     │   covers and what has been read — none │
                     │   of it ever sent (§5.10, §5.11)       │
                     └───────────────┬────────────────────────┘
                                     │  HTTP (fetch + SSE + page PUTs)
                     ┌───────────────▼────────────────────────┐
                     │  apps/api  (FastAPI, no torch)         │
                     │                                        │
                     │   POST /chapters          — negotiate  │
                     │   PUT  /chapters/{id}/pages/{hash}     │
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
                     │   1. assemble  (uploads + pred cache)  │
                     │   2. detect    (svr.detect.*)          │
                     │   3. manifest  (svr.reader.*)          │
                     │   weights fetched from object storage  │
                     └───────────────┬────────────────────────┘
                                     │
                     ┌───────────────▼────────────────────────┐
                     │  Storage  (Spaces, or local disk)      │
                     │    {prefix}jobs/{jobId}/status.json    │
                     │                        pages.json      │
                     │                        preds/*.json    │
                     │                        manifest.json   │
                     │                        pages/*.jpg     │
                     │                          ↳ pre-pivot   │
                     │                            jobs only   │
                     │    {prefix}uploads/{jobId}/{pageHash}  │
                     │    {prefix}preds/{detector}/{rev}/…    │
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

**Changed again by the pivot (2026-08-27).** There used to be a fourth participant that
this diagram never drew but the worker's stage 1 assumed: the upstream site. The worker
made outbound requests to MangaKatana or MangaPlus and pulled a chapter's pages down on
the user's instruction. That arrow is gone in both directions. Nothing in the deployment
now fetches third-party content, and no request the API accepts can cause it to (§4.1,
§4.10). What took the upstream site's place is the browser: it unpacks the archive,
hashes each page, and uploads the pages the server does not already have an answer for
(§4.1, §4.9). The API is a store-and-forward point for those bytes and never reaches
outward for them. Everything downstream of stage 1 — batched detection, manifest
publication, the claim/report protocol, SSE fan-out — is untouched by this, which is
why the diagram otherwise reads the same.

The browser's second job is the one the diagram's arrows cannot show, because it
involves no network at all: it is also where the *rendering* copy of the chapter lives.
The server holds a page's bytes only for as long as it took to panel it, and for a page
answered from the prediction cache it never receives them, so the reader draws from the
browser's own store rather than from `pages_base` (§5.9, §5.7). Panel geometry travels;
page images do not.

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
│   │   │   │   ├── ids.py      # jobId = chapter content hash — see §4.9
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
│   ├── download/               # DELETED entirely (§6.1) — nothing fetches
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

> **What the pivot removed from this tree.** `svr/download/` in its entirety —
> `mangakatana/` and `mangaplus/` (connectors and browse scrapers) first, then
> `base.py` and `fetch.py` when the assembly stage landed and took the last
> caller of the typed-error ladder with it (§6.1) — plus
> `svr_api/routes/search.py`, `svr_api/catalog.py` and the browse/catalog
> response models in `svr_api/schemas.py` (§4.1, §4.2), `scripts/build_catalog.py`,
> and the search UI under `apps/web/src/`.
> The DO Spaces bucket's `catalog/mangaplus/` prefix, which held the pre-built
> series index `GET /catalog` served, is orphaned with them — see
> `docs/deployment.md`.
>
> **And two things this tree never grew.** `apps/worker/` (package `svr_worker`)
> is a third app and is not drawn here at all — §2 and §4.5 describe it.
> `apps/labeler/` (package `svr_labeler`) is a fourth, and not part of the webapp: a
> local page and CLI that labels pages with Claude and SAM 2.1 and scores the result
> against the hand labels. Balloon tails get a second request per panel, on an
> enlarged crop, because they are too small to find on the whole page. It is never
> deployed and nothing here depends on it.
> `apps/web/src/lib/library/` is the library: the source interface, the local
> provider, the `svr:library` catalogue, the scan, the covers and the reading
> rules (§5.10, §5.11), with its screens under `components/library/` and
> `routes/{library,series}.tsx`. Read the directories rather than this tree; it
> is the shape the repo was planned to have, not the shape it has.

**Why not Turborepo/Nx:** two apps, one shared lib, two toolchains (Python + Node). A Makefile is enough; adding a JS-centric monorepo tool for a mostly-Python project buys nothing right now. Revisit if we add more Node packages.

**Why keep `src/svr/` where it is:** the existing pipeline works and has tests. Moving it to `packages/svr/` is churn with no benefit for this milestone. `apps/api` imports it via a path dependency in its `pyproject.toml`.

---

## 4. Backend — `apps/api` (FastAPI)

### 4.1 Endpoints

| Method | Path | Purpose | Success | Notable errors |
|---|---|---|---|---|
| `POST` | `/chapters` | Negotiate: page list in, needed pages out | `202`/`200 ChapterSubmitResponse` | `422` malformed body or `too_many_pages`, `429 rate_limited`, `503 queue_full` |
| `PUT`  | `/chapters/{id}/pages/{hash}` | Upload one page's raw bytes | `200 JobStatus` | `400 hash_mismatch`, `404` unknown job or page, `409 not_accepting_pages`, `413 request_too_large` |
| `GET`  | `/jobs/{id}` | Poll status snapshot | `200 JobStatus` | `404` |
| `GET`  | `/jobs/{id}/events` | SSE status stream | `200 text/event-stream` | `404` |
| `GET`  | `/chapters/{id}/manifest` | Reader manifest | `200 Manifest` | `404`, `409 not_ready` |
| `GET`  | `/chapters/{id}/pages/{file}` | Page image | `200 image/*` | `404` |
| `GET`  | `/healthz` | Liveness (for dev) | `200 {status:"ok"}` | — |

Deliberately omitted: delete-chapter, retry-endpoint. Retry is implicit: re-submitting a `failed` job either replays the cached failure or rebuilds it, depending on whether anything was ever decided about the chapter (see §4.9).

**Ingestion is a negotiation, then an upload.** `POST /chapters` carries no image bytes. It takes the ordered page list — `{hash, name, width, height}` per page, the hash being the client-computed SHA-256 of that page's raw bytes — plus the chapter's labels, and answers `ChapterSubmitResponse{status, needed_pages}`: `202` for a job it just created, `200` for one that already existed (a cache hit, one in flight, or a half-panelled chapter picked back up, §4.9). `needed_pages` is the subset of the submitted hashes whose bytes the server does not already hold: neither a prediction in the cross-user cache `preds/{detector}/{revision}/` nor an upload already sitting against this job. The client `PUT`s exactly those and nothing else. The last needed page to land moves the job to `queued` and enqueues it exactly once; a submission whose `needed_pages` comes back empty is answerable from cache and is enqueued immediately.

**Page names are a contract the client has to meet.** Each `PageRef.name` must be a plain basename, and the names in one submission must be distinct *by stem*: `001.jpg` alongside `001.png` is refused. A page's name is its filename in the worker's scratch directory, the stem its prediction is stored under, and the key the manifest looks that prediction up by, so two pages that collide on it are two pages the manifest cannot tell apart and one of them would sit `pending` for the life of the chapter. There is no safe repair — renaming would hand the client back a manifest naming a page it never sent — so the contract is enforced twice: the negotiation refuses the submission with a `422 invalid_page_names` naming the offenders, and `_page_specs` re-checks in the worker (as `internal`, with both names in `error.log`, §4.5) so the two ends cannot drift apart silently. The same check is what stops a name escaping the job's scratch directory, which is why it is a rejection rather than a sanitisation.

**The page hash is in the path because the server checks it.** Every uploaded body is re-hashed and a mismatch is refused with `400 hash_mismatch`. That is the cache-poisoning defence, and it is what makes a *shared* prediction cache safe: predictions are keyed by page hash and read by everyone, so bytes accepted under a hash they do not have would hand somebody else's chapter an answer computed from this one. The upload is idempotent — re-sending a page that already landed is a no-op that returns the current status — which is what lets a client retry a request whose response it never saw. It is deliberately **not** rate limited: one chapter is one submission and hundreds of uploads, so a per-request budget here would throttle the very clients the submission limiter already counted once (§4.13).

**What this replaced, and the interval in between.** Until 2026-08-27 the route took a MangaKatana chapter URL and answered `202` for a fresh one, `200` for one already known, `400 invalid_url` for anything else. When the connectors were deleted it spent one increment answering `503 ingestion_disabled` to every well-formed submission, keeping both the route and its request body rather than deleting them: the route because it was the seam the replacement would fill, and a typed `503` is an answer a client can render where a `404` would read as a bug and a `400 invalid_url` would be a lie about whose fault it is; the body because validating and discarding it kept the client's failure modes unchanged across the gap. That reasoning did its job and is now spent — nothing returns `ingestion_disabled`, and `CreateChapterRequest` describes pages rather than a URL. **Everything downstream of submit was unaffected throughout**, which is why the rest of this section reads the same as it did before either change.

**Browsing is gone, and it is worth recording what it was.** Five routes lived in this table until 2026-08-27: `GET /search` and `GET /titles/{titleId}/chapters` over MangaPlus, `GET /search/katana` and `GET /titles/katana/{slug}/chapters` over MangaKatana, and `GET /catalog` over a pre-built series index held in Spaces. They shipped as two independent route pairs rather than one merged surface, and the reason was good: neither source carried the other's metadata (MangaPlus is keyed by an integer `titleId` and answered from a cached title catalogue, MangaKatana by a string `slug` scraped from server-rendered HTML, because it publishes no API at all), so a merged model would have been mostly-null on both sides. The one field they shared on purpose was `viewer_url`, which the client POSTed to `/chapters` — that kept the submit path identical whichever group a chapter came from, and it is the part of the design worth reusing if Vanga ever browses anything again.

What retired them is not a flaw in that design. It is that the service no longer fetches third-party content on a user's behalf at all (§4.10, §7), so there is nothing left to browse.

### 4.2 Pydantic models

Lives in `apps/api/svr_api/schemas.py`. These are the wire contract — the frontend generates its TS types from these (see §5.6).

> **The listing below is the original design and has drifted; `schemas.py` is
> the authority.** Since it was written: `JobStatus` grew `batches` (§4.3a) plus
> `state_started_at` and `state_durations_ms` for per-phase timings, and its
> `model` became nullable because the API loads no detector and cannot know at
> submit time which one will run; `ModelInfo.name` widened to the four detectors
> the worker can load; the error codes became a standalone `ErrorCode` alias with
> `abandoned` added (§4.16); `Page` grew `pending` and `Manifest` grew `complete`
> and `batch_size` (§4.3a); and the worker protocol added `QueuedJob`,
> `JobStatusUpdate` and `WorkerDirective` (§4.17). Read the file for the real
> shapes.
>
> **Deleted on 2026-08-27 with the browse routes (§4.1):** `TitleSummary`,
> `SearchResponse`, `ChapterSummary`, `TitleChaptersResponse`,
> `KatanaChapterSummary`, `KatanaTitleSummary`, `KatanaSearchResponse`,
> `KatanaTitleChaptersResponse`, `CatalogTitle`, `CatalogResponse`. They post-date
> the listing below, which is why this note names them rather than the listing
> showing them struck through.
>
> **The request half of the listing is counterfactual, and so is one field of
> `JobStatus`.** `CreateChapterRequest.url` is gone: the request is now
> `{pages: list[PageRef], chapter: ChapterMeta}`, and `PageRef`
> (`hash`/`name`/`width`/`height`), `ChapterSubmitResponse` (`status` +
> `needed_pages`) and `PageManifest` (the persisted submission, §4.8) are new
> alongside it. `ChapterMeta` lost `page_count` — it is `len(pages)` on the
> submission, and a second copy could only disagree — and gained `filename`, the
> archive the reader opened, so a job can be shown back in the terms it was
> submitted in. `JobStatus.source_url` is gone and `JobStatus.chapter` carries
> the labels instead (§4.15). The `hash` field is pattern-constrained to
> lowercase hex SHA-256 at the schema boundary, because it is a storage key:
> an unconstrained string would let a submission name any object under
> `uploads/` or `preds/`.
>
> **Half the declared error codes are unreachable.** `invalid_url`,
> `source_unreachable`, `chapter_not_found` and `download_failed` name failures
> of a fetch that no longer happens, and no path produces any of them. Removing
> them is a wire-contract change that buys nothing; they are also the vocabulary
> a stored pre-pivot `status.json` may still use. `detect_failed` is unreachable
> for a different reason and should not be lumped in with them: a detector crash
> propagates to `run_job`'s general handler and lands as `internal`, and the code
> is held in reserve for the finer-grained classification that would distinguish
> the two. What a live job can actually carry today is `internal`, `interrupted`
> or `abandoned`.
>
> **`PageManifest` has no `needed` field, and that is a decision.** It briefly
> persisted the negotiate-time `needed_pages` answer so the worker could tell
> "this page came from a stranger's cached prediction" from "this page's bytes
> are in `uploads/`". That answer goes stale the moment anyone else's job fills
> the cache, and on a resume it would miss the predictions the job's own first
> run cached — so the worker probes the cache per page instead (§4.5), one extra
> round-trip for an answer that is always current.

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

> **`downloading` reversed direction with the pivot, and the diagram below is
> updated for it.** It now means "receiving page bytes from the browser that
> submitted the chapter", and it is the API that sets it, not a worker. The name
> survived because the phase still means "the pages are being assembled" and
> renaming it would have invalidated every stored `status.json` for a cosmetic
> gain. The consequence that matters: a job in `downloading` is owned by nobody,
> so `CLAIMED_STATES` is just `{detecting}`, the stale-job reaper skips it, and a
> submitter who stops uploading is failed as `abandoned` by
> `registry.abandon_idle_uploads` rather than as `interrupted` by the reaper
> (§4.11, §4.16). Every edge below is live: the assembly stage landed, and a
> fresh job traverses the graph in full. Note that **no worker ever sets
> `downloading`** — assembly runs as a message over `queued` and the next state a
> worker reports is `detecting` (§4.5). The state is the API's alone.

```
                      ┌─────────────┐   submitter stops uploading
POST, pages needed ─► │ downloading │ ───────────────────────────► failed(abandoned)
                      └──────┬──────┘
                             │  last needed page uploaded
                             ▼
                      ┌──────────┐   nobody waiting, at claim or
POST, all cached ───► │  queued  │ ───at the start of assembly─► failed(abandoned)
                      └────┬─────┘
                           │           a page has neither a cached
                           ├──prediction nor uploaded bytes──► failed(interrupted)
                           │
                           │  assembled; detection begins
                           ▼
                      ┌───────────┐   detection fails
                      │           │ ─────────────────────────► failed(internal)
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
* **`queued` covers assembly, so it does not imply "not yet claimed" either.** The worker reports assembly as a message with no state change, so a job being assembled is `queued` with a worker already on it. No new state was introduced for the phase, which reads oddly next to the old `downloading` until you notice the asymmetry: that state named minutes of fetching a chapter over the public internet, and this one names seconds of reading objects out of the same region. The consequence worth holding on to is that both terminal outcomes of assembly — `abandoned` at its start, `interrupted` when a page has no answer anywhere — leave `queued`, not `detecting`.

State transitions are the **only** thing that emits SSE events (see §4.7). Progress updates within a state (e.g. detection page 3/24) also emit events, throttled.

**`downloading` is the exception, and deliberately so.** A page `PUT` bumps the job's presence clock (§4.16) but does not write its status, so the state broadcasts twice in its life: once on entry, carrying "Waiting for N of M pages…", and once when the last needed page turns it into `queued`. Per-page upload progress is the client's own — it knows exactly how many pages it has sent — and routing each one through `registry.update` would buy a duplicate of that at the cost of a storage write and an SSE broadcast per page.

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
* **Every manifest names every page, including the first.** The first
  one is published after batch one — there is no earlier all-pending
  publish, and this bullet used to claim one went up "as soon as the
  download finishes", which was never what the code did. What the
  property buys is unchanged and is the reason it is worth stating: the
  reader learns the chapter's real length from the first manifest it can
  fetch rather than watching it grow. Pages not yet detected carry
  `pending: true` with their true dimensions and no panels; the reader
  blurs the page art behind a spinner rather than treating a panel-less
  page as filler.
  The dimensions come from the submitted page list (§4.1), so a page
  whose image the worker never touched — one answered from the
  prediction cache — is still described exactly.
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
> `fetch`/`create` around a public `create_lock`, and `create` takes the
> submitted `ChapterMeta` where it used to take a `source_url`;
> `load_from_disk` is `load_from_storage`, and it no longer blanket-fails
> every non-terminal job (§4.11) — it returns the resumable ones. The
> registry also tracks three things that are deliberately **not** on
> `JobStatus`, because they would each cost a durable write and an SSE
> broadcast per client request: `_last_interest` (presence, §4.16),
> `_handoffs` (displacement budget, §4.17) and `_pending_uploads` (the
> page hashes a submitting client still owes, §4.1). The last is in memory
> only and that is a decision, not an oversight: a process replacement
> mid-upload already fails the job — it is non-terminal with no manifest,
> so `load_from_storage` marks it `interrupted` — and the client
> re-submits. `record_upload` does its test-and-claim in one synchronous
> step, with no `await` between "is anything still missing?" and "then it
> is mine to queue", because a browser uploads several pages at once and
> two handlers can both be one page short when they start. Read
> `svr_api/jobs/registry.py` for the real surface.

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

> **Moved.** This now lives in `apps/worker/svr_worker/pipeline.py`. Progress is
> pushed to the API over HTTP instead of mutating a registry in the same process,
> and the single-slot semaphore is replaced by `SVR_WORKER_CONCURRENCY`. Stages 2
> and 3 are as sketched below; stage 1 is not, and the rest of this callout is
> about that. The sketch's typed-exception ladder went with the connectors that
> raised it: `run_job` now catches `MissingPagesError` as `interrupted` and
> everything else as `internal`, uploading the traceback to the job's
> `error.log`. `svr_worker/pipeline.py` is the authority.
>
> **Stage 1 is assembly, and it fetches nothing.** `_fetch_pages` replaced
> `_do_download`, which had spent one increment as a bare `raise` after the
> connectors were deleted (§6.1). It reads `jobs/{id}/pages.json` — the
> submission as persisted, and the only record of the chapter's page order and
> filenames, since uploads are keyed by content hash and a hash is orderless —
> and puts exactly one answer per page into scratch:
>
> * the **cross-user prediction cache** first (`preds/{detector}/{revision}/`,
>   §4.9). A hit answers the page outright: no image is pulled and the page is
>   never detected. The cache is probed per page rather than trusting the
>   `needed_pages` answer given at submit time, because that answer goes stale —
>   somebody else's chapter can have panelled the same page in between, and on a
>   resume it would miss what this job's own first run cached.
> * the job's own **uploads** (`uploads/{id}/{page_hash}`) otherwise.
> * a page with neither fails `MissingPagesError` → `failed(interrupted)`. That
>   is retryable and deliberately not a verdict on the chapter: nothing was
>   decided about it, and re-submitting re-negotiates the page list, asks the
>   client for exactly what is missing and runs it properly (§4.9).
>
> Pulls run at `SVR_DOWNLOAD_CONCURRENCY` at a time. Every pull is allowed to
> settle before a failure is surfaced, because `run_job` deletes scratch on its
> way out and doing that underneath a thread still writing into it turns one
> clear failure into two confusing ones.
>
> **Fresh and continuation converged on one stage.** `_restore_scratch` is gone:
> a continuation runs the same assembly a fresh job does. What makes that work
> is that each batch's predictions are written to the *cache* as well as to the
> job's own `preds/` as the batch completes, so re-assembling a half-detected
> chapter finds its earlier batches sitting in the cache and `_completed_batches`
> counts them exactly as before. `resume` therefore carries no information the
> pipeline needs — it only changes the message shown while scratch is rebuilt —
> which is what makes running a continuation twice harmless. The one exception is
> a chapter that predates the upload flow and has no page list to read;
> `_restore_legacy_chapter` keeps the old wholesale-prefix restore for exactly
> those, and they are the only jobs that still have images under
> `jobs/{id}/pages/` (§4.8).
>
> **A cached page still belongs to its batch.** Pages assembly already answered
> stay part of the batch they fall in, because they are part of the chapter's
> shape and its progress counters; they are simply not predicted again, and a
> batch with nothing left to do skips the predict call altogether. The case to
> watch is the whole chapter coming back cached: there is then no batch loop to
> publish anything, and the manifest still has to go up, because it is the
> artifact that makes the chapter readable and a `ready` job without one is
> discarded as stale the next time anyone asks for it (§4.9). That path is
> published explicitly for exactly this reason.
>
> **No worker ever reports `downloading`.** Assembly announces itself as a
> message over `queued` and the next state reported is `detecting`. The state
> still exists and still means "the pages are being collected", but it is the
> API's, set while the browser is uploading (§4.3).
>
> **It can also stop early.** `run_job` obeys the API's answer to a status
> report at two stage boundaries — the *start* of assembly, and after each
> detection batch — unwinding via `JobAbandonedError` or `JobHandedOffError`
> (§4.16, §4.17). Neither is a failure, so neither reports one. The check used
> to sit *after* the download, which was right while that stage cost minutes:
> the question then was whether the reader was still there after a long fetch.
> Assembly costs seconds, so the useful question moved to the front — there is
> no point assembling a chapter to discover afterwards that nobody wants it. The
> per-page heartbeats still deliberately ignore that answer: they fire from a
> detector thread, and raising there would land inside model code
> mid-forward-pass.
>
> **`uploads/{id}/` is deleted here, and only here.** It holds the only copies of
> the user's page bytes and exists only to be detected, so the pipeline drops it
> on `ready` and on a failure nobody will retry, and keeps it on a hand-off (the
> continuation still needs the pages it has not reached), on `abandoned` and on
> `interrupted` (both are re-submittable, and the re-submission's `needed_pages`
> skips whatever bytes are still there). The delete is best-effort and runs
> *after* the terminal report, never before: a delete that fails must not be the
> reason a finished chapter is reported as broken. See §4.8.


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

**Why `asyncio.to_thread`:** all three pipeline stages are blocking (object-storage round-trips, PyTorch inference, filesystem work). We don't want them to freeze the event loop and stall SSE writes to other clients. The first item read "network I/O in `curl_cffi`" while stage 1 fetched from an upstream site; the blocking calls are now `Storage` reads and writes, but the reason to keep them off the loop is the same one.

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
data: {"job_id":"a1b2…","state":"downloading","message":"Waiting for 12 of 40 pages…","chapter":{"series":"…","chapter":"12","title":null,"filename":"…"}}
```

### 4.8 Filesystem layout per job

> **Moved to object storage.** The layout below is preserved as *keys* under
> `svr_api.storage.Storage` (see `svr_api/jobs/keys.py`), not as files on the API's disk.
> The worker keeps a disposable scratch directory while a job runs.


```
jobs/{jobId}/
├── status.json      # persisted JobStatus (includes all metadata from §4.15)
├── error.log        # full traceback if state=failed; absent otherwise
├── pages.json       # the submission's ordered page list: name, hash, dims (§4.9)
├── pages/           # PRE-PIVOT JOBS ONLY — page images fetched server-side
│                   # before 2026-08-27. Nothing writes this any more.
│   ├── 001.webp
│   └── ...
├── preds/           # magi outputs for this job (kept for debugging)
│   ├── 001.json
│   └── ...
└── manifest.json    # served at /chapters/{id}/manifest with pages_base rewritten

uploads/{jobId}/{page_hash}                    # page bytes as PUT by the client;
                                               # the server's only copies, ever
preds/{detector}/{revision}/{page_hash}.json   # cross-user prediction cache
```

**`pages/` is settled, and the answer is "legacy only".** This entry was an open
question for one increment: the assembly stage might have re-published the
client's uploads as per-job page images, which would have kept
`GET /chapters/{id}/pages/{file}` meaningful and the reader unchanged. It does
not. The pipeline is built against a client that already holds the archive it
submitted and renders the chapter from that copy, so the worker writes no page
images at all. What remains under `jobs/{id}/pages/` is chapters created before
the pivot, whose pages were fetched server-side; the page route and
`_restore_legacy_chapter` (§4.5) exist for them and for nothing else. Nothing
under `jobs/` can be assumed to contain source images.

**The consequence that was open here is now closed.** This paragraph used to say
that the manifest endpoint rewrites `pages_base` to `/chapters/{id}/pages` for
every job it serves, so a post-pivot manifest handed to the reader as-is points
every page at a route that will 404, and that the frontend still owed an
override. The rewrite is unchanged and still right for a pre-pivot chapter; what
landed is the override. `apps/web` hands the reader a map of page name to blob
URL out of its own IndexedDB store and the reader prefers it, falling back to
`pages_base` when there is no local page for that name (§5.7, §5.9). So
`pages_base` is now the *legacy and standalone* path — pre-pivot chapters,
`svr-reader serve`, and the bundled demo — rather than the only one.

The other half of that consequence is not a bug to be closed at all, and is
worth stating where the storage layout is described: **for a page answered from
the prediction cache, the server never receives the bytes.** It is not in
`needed_pages`, so it is never uploaded, so `uploads/{id}/` never holds it and
neither does anything else here. The browser that opened the archive holds the
only copy in existence. That is the intended end state rather than a gap, and it
is why a chapter opened from a shared link shows the reader's "not on this
device" overlay instead of broken images (§5.9).

`uploads/` holds the page bytes the client sent, written by
`PUT /chapters/{id}/pages/{hash}` before the job is queued and read back by
assembly. **The sweep that was missing is now written** (§4.5), and it is not
"delete on any terminal outcome" as this section had predicted:

| Outcome | `uploads/{id}/` | Why |
|---|---|---|
| `ready` | deleted | The predictions outlived them, in the cache and the job's `preds/` |
| `failed`, non-retryable | deleted | A verdict: the chapter will not be re-run, so its bytes are dead weight |
| `failed(interrupted)` | **kept** | Retryable. The re-submission's `needed_pages` skips whatever is still there |
| `failed(abandoned)` | **kept** | Same, and a reader who comes back re-enters through that submission |
| hand-off | **kept** | The continuation has not reached those pages yet; they exist nowhere else |

The delete is best-effort and runs after the terminal report, so a failing delete
leaves bytes for a future retention sweep rather than a job reporting a failure it
did not have. A job in `downloading` or `detecting` still owns the only copy of
its pages, which is why the operational advice in `docs/deployment.md` is to leave
those alone.

`preds/` is the global cache §4.9
describes: namespaced by
detector+revision because the same page panelled by two model versions is two
different answers, shared across users because coordinates are geometry about
a page, not a copy of it. Changing `SVR_DETECTOR`/`SVR_MODEL_REVISION` starts
a fresh namespace and orphans the old one — see docs/deployment.md for the
cleanup. A change to the detection *code* does not: a page already in the cache
keeps the boxes it was first given.

**Double pages are detected in halves.** `magi_v2_ultra` sees every image at about
800x1333, so on two pages scanned as one everything is a third smaller and small
lettering is missed. `svr.detect.double_page` therefore detects an image 1.2 to 1.8
times as wide as it is high three times: whole, then each half, with the boxes moved
back onto the whole image. If the first pass finds a panel across the middle, the page
stays whole. That check comes before the search for a blank gap, which only picks where
to cut, because a drawing over both pages can have a blank column too. The manifest
still has one page per uploaded image. Reading order follows the same rule: the right
page is finished before the left one unless a panel joins them
(`svr.core.order.order_page_panels`). Pages cached before this change keep their old
boxes, but get the new order when their manifest is next built.

**Tall pages are detected through a sliding window.** A page more than 2.2 times as
high as it is wide, such as a stretch of a webtoon, shrinks until almost nothing is
found. `svr.detect.tall_page` slides a window twice as high as the page is wide down it,
half a window at a time, and merges the results: a whole box replaces its parts, and a
panel taller than the window is joined from them. The page itself is never cut, so its
hash and its one manifest entry stay as they are.

**Served manifest ≠ on-disk manifest.** The pipeline writes `manifest.json` with `pages_base: "pages"` (relative) so it stays compatible with `svr-reader serve`. The API rewrites `pages_base` to the absolute URL `/chapters/{jobId}/pages` on read, so the iframe can find images regardless of where the reader HTML is hosted.

**Why keep `preds/`:** if we later add "re-detect with different postprocess knobs," we already have the raw magi output. Also useful for debugging bad manifests.

### 4.9 Cache / dedupe semantics

**A job is identified by its content.** Each page's identity is the SHA-256 of
its raw image bytes (computed client-side during extraction, re-verified by the
server at upload); the chapter's identity — and the job id — is
`chapter_id_for(page_hashes)` in `svr_api/jobs/ids.py`: SHA-256 over the
ordered, newline-joined page hashes, truncated to 32 hex chars. Order is part
of identity, because the manifest's page order is part of what the id names.

Three properties fall out, and they are the point:

- **Dedupe is stronger than the URL hash ever was.** Two people holding
  byte-identical chapters (the common case for a popular release) collapse to
  one job id — one manifest, one detection run — no matter how their archives
  were packed or named. The URL hash could not even see that case.
- **Partial overlap dedupes per page.** Predictions are cached globally per
  page hash (`preds/{detector}/{revision}/{page_hash}.json`, §4.8), so a
  chapter sharing 38 of 40 pages with anything ever processed sends 2 pages to
  the worker. Only the prediction JSON is shared between users; page bytes
  never are (uploads are per-job and transient).
- **The id length is a security parameter, not a URL-aesthetics choice.** The
  id keys a cache shared between users. At the old 16 hex chars (64 bits) a
  collision is ~2^32 work — feasible — and whoever finds one overwrites
  someone else's chapter. 32 hex (128 bits) puts that out of reach. Each page's
  claimed hash is verified server-side before its bytes are stored, which is the
  matching defence one level down: see the `400 hash_mismatch` row in §4.1 and
  `upload_page` in `svr_api/routes/chapters.py`.

What byte-identity deliberately does not catch: two different *rips* of the
same chapter (re-encoded JPEGs hash differently). That is the correct v1
boundary — exact, cheap, unambiguous; perceptual hashing could close it later.

**The cache is filled a batch at a time, and that is what makes resume work.**
The worker writes each prediction twice as its batch completes: to
`jobs/{id}/preds/`, which is a debugging copy scoped to this run, and to
`preds/{detector}/{revision}/{page_hash}.json`, which outlives the job. The
second write is not only an optimisation for the next reader. It is also how a
half-detected chapter finds its own earlier work: assembly reads the cache
(§4.5), so a continuation rebuilds the prefix it already produced from the same
place a stranger's overlap would come from, and needs no cursor to say where it
got to. Two details fall out of the cache being global:

* A cached prediction carries whatever filename the chapter that *first*
  panelled the page used, so `_adopt_prediction` rewrites its `image` field to
  this chapter's page name. It round-trips through the prediction loader rather
  than patching the JSON, which also means a corrupt cache entry fails at
  assembly, named and attributable, instead of surfacing as a page that stays
  pending for the life of the chapter.
* A pre-pivot chapter's predictions are **not** filed into the cache. It is
  keyed by page content hash and nothing ever hashed those pages; there is no
  key to file them under (§4.5).

The namespace is always the `SVR_DETECTOR`/`SVR_MODEL_REVISION` pair as
configured, never the revision the loaded model reports about itself. See §4.13
— getting this wrong is silent, and costs every cache hit.

The retired scheme, kept as the record of what a job ID used to mean:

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

`POST /chapters` behaviour. The ladder is keyed on what the registry answers for the
derived job id — `fetch()`, not `get()`, so a job processed before the last restart is
still a hit, its `status.json` having outlived the process. The old version of this
table said "folder does not exist"; artifacts moved to object storage (§4.8) and the
question is now "does the registry know this id, and is what it knows still usable":

| What the registry has                                        | Code  | Behaviour                                                                                          |
|--------------------------------------------------------------|-------|----------------------------------------------------------------------------------------------------|
| nothing                                                       | `202` | Create, write `pages.json`, answer `needed_pages`. Non-empty ⇒ `downloading`; empty ⇒ enqueued at once |
| `ready` with a manifest                                       | `200` | Cache hit. `needed_pages: []`                                                                        |
| `queued` or `detecting`                                       | `200` | Join in flight. `needed_pages: []`                                                                   |
| `downloading`                                                 | `200` | Join an upload in progress; `needed_pages` is recomputed from storage, so a reopened tab can finish what it started |
| `failed` with a verdict (`internal`, …)                        | `200` | Returned **as-is, no rerun**. `error.code`, `error.message` and the server logs remain available      |
| `failed(abandoned)`/`failed(interrupted)` **with** a manifest | `200` | `registry.resume()` plus a continuation on the low lane. `needed_pages: []` — the pages are already durable |
| the same **without** a manifest, or `ready` whose manifest is gone | `202` | Discarded (`_discard_job`) and rebuilt as if new                                                |

Two consequences worth stating plainly. **A `200` never asks for bytes except from a
`downloading` job**, because every other state is already past needing them. And
**resuming is the common way back into a half-built chapter**: a reader returning to
one that was dropped or orphaned re-enters through this same `POST`, and the `202`
rebuild is the fallback for when there is provably nothing to salvage (§4.17).

The frontend can distinguish "fresh" from "reused" purely from the response code, but doesn't have to — the same SSE subscription works either way.

**No auto-retry policy.** A failed job stays failed forever until it is manually deleted. This used to say `rm -rf data/jobs/{jobId}`, which stopped being true when artifacts moved to object storage (§4.8): the objects to remove are the `jobs/{jobId}/` key prefix, and the API also has to be told, or its in-memory registry keeps answering for a job whose artifacts are gone (see the GC row in §7). Rationale: the user asked for full visibility into what went wrong, and silent re-runs would mask flaky detector behaviour or bad chapter URLs. A DELETE endpoint / retry button can be added later once we understand the real failure modes.

**Exception: failures that reached no verdict.** `RETRYABLE_ERROR_CODES` in `svr_api/schemas.py` lists the codes where nothing was ever *decided* about the chapter — the worker died holding the claim (`interrupted`, §4.11), or the job was dropped because nobody was waiting for it (`abandoned`, §4.16). Re-submitting one of those discards the job and rebuilds it (`202`) rather than replaying the cached failure. The reasoning above does not apply to them: there is no diagnosis to preserve, and since the error card offers no retry, caching them would leave the chapter permanently unopenable.

**Concurrency at the create step:** the whole ladder above runs under one global `asyncio.Lock` (`registry.create_lock`), including the per-page cache probes that compute `needed_pages`. The original note said the critical section was short — a `Path.exists` and a `mkdir` — and that stopped being true when the negotiation arrived: a long chapter costs about a second of probes in there. It is still the right trade against a submission budget of ten per client per hour, because the alternatives are two tabs creating the same job, or a joining client reading a page list that is still being written. The probes run at a bounded concurrency (16) so a 400-page negotiation does not open 400 connections to Spaces to answer itself.

### 4.10 URL validation — retired 2026-08-27

> **Retired with URL ingestion itself.** This section specified two layers of
> validation on a submitted chapter URL: `HttpUrl` on `CreateChapterRequest`,
> catching malformed input at request-parse time with a `400`; then a domain
> layer in `normalize_url`, enforcing a host allowlist (`SVR_ALLOWED_HOSTS`) and
> delegating the path-shape check to whichever connector owned the host. The
> MangaKatana shape it enforced was
> `^/manga/[a-z0-9._-]+/c[0-9]+(\.[0-9]+)?(v[0-9]+)?/?$`, derived from the
> reference URL `https://mangakatana.com/manga/boku-no-hero-academia.551/c1`.
> None of it exists now: `normalize_url`, the `allowed_hosts` setting, and both
> connectors' URL parsers were removed together.

**Why it was there, and why the argument was right.** Checking up front turned a bad submission into an honest `400` in milliseconds instead of a confusing download failure minutes later, which is a real UX win paid for with some rigidity — the section said plainly that if real chapter URLs started failing, the regex should be loosened or dropped. It also earned a second job once MangaKatana became browsable: a scraped link the regex would refuse was evidence that the site had changed its URL shape, so the scraper dropped such links rather than listing chapters that could never be submitted. Both arguments survive the thing they were about. Any validator standing between untrusted user input and a pipeline that costs minutes of CPU wants exactly this shape, and the upload flow will need its own version of it.

**What retired it was not the validator but what it validated.** The reasoning recorded for the pivot (§7) is that Vanga fetching a chapter from a third-party site on a user's instruction is the fact pattern the CJEU decided in *VCAST v RTI*: a service that reproduces content on the user's behalf is making that reproduction itself, and does not shelter behind either the user's private-copying exception or the hosting safe harbours. A hostname allowlist cannot help with that, because the allowlist is precisely the mechanism by which the service, rather than the user, chose the source. Content the user supplies moves the reproduction back to the user, which is where the original design had assumed it was.

### 4.11 Restart recovery

On `lifespan` startup, `registry.load_from_storage()`:

1. Walks every `jobs/*/status.json` in storage.
2. Loads each into memory.
3. For a job in a non-terminal state (`queued`, `downloading`, `detecting`), branches on whether it published a manifest:
   * **It did** — at least one batch of predictions is durable and every page still has an answer somewhere. The job keeps its state and is returned to the caller, which puts it back on the queue as a continuation (§4.17). `_last_interest` is seeded so a chapter nobody comes back to is dropped on the normal §4.16 schedule instead of panelling itself for an empty room.
   * **It did not** — nothing to resume from, so it is mutated to `failed(interrupted)` and written back, as before.
4. `pages.json`, `uploads/{id}/` and whatever is in the prediction cache are left alone either way. For a resumable job they are the *input* to the continuation, not litter — the continuation re-runs assembly from them exactly as a fresh job would (§4.5). This step used to talk about partial `pages/` and `preds/` being rebuilt into scratch by `_restore_scratch`, which no longer exists; only a pre-pivot chapter still resumes that way.

A job in `downloading` always takes the second branch: it has published no manifest, and the set of pages its client still owed lived only in the old process's memory (§4.4). It becomes `failed(interrupted)`, which is retryable, so re-submitting the same chapter rebuilds the job. The upload itself is not lost with it: `_discard_job` deletes the `jobs/{id}/` prefix and `uploads/{id}/` is not under it, so `needed_pages` on the rebuild still sees every page that had already landed and asks only for the rest. The browser is holding the archive either way, which is what makes this recoverable at all.

**The original rationale was the opposite, and it was right at the time.** It read: *"resuming a partial job is fragile (mangakatana might have rotated URLs, magi crashed for a reason). Failing fast lets the user retry."* That held while a partial job meant a half-finished download of unknown integrity. Two things changed it:

* Progressive detection (§4.3a) made "partial" a well-defined prefix rather than an unknown state. Batches complete in order and their predictions are uploaded *before* the batch is announced, so what is in storage is always a consistent prefix, and `_completed_batches` can read the resume point straight off it. Nothing is inferred.
* Hand-offs (§4.17) made a mid-life queued job normal rather than exceptional. Failing fast now means a redeploy kills a chapter someone is actively reading, along with every batch already panelled.

The old worry has not disappeared, it has just moved: a job that *crashed* (`internal`) is still terminal and still never auto-retried (§4.9). This sentence used to name `detect_failed` and `download_failed`; neither is reachable now (§4.2). Only failures where nothing was ever decided about the chapter are resumable.

### 4.12 Error taxonomy

All errors that reach the user go through one of these paths:

- **Refusals at `POST /chapters`**, all rendered inline where the chapter was opened: `422` for a malformed body or `too_many_pages` (over `SVR_MAX_PAGES_PER_CHAPTER`), `429 rate_limited` with a `Retry-After`, `503 queue_full` when the fresh lane is full. This bullet used to read `400 invalid_url` for a URL failing Pydantic or `normalize_url`; both the code and the validator are gone (§4.10).
- **Refusals at `PUT /chapters/{id}/pages/{hash}`**: `400 hash_mismatch` when the bytes do not hash to the name they were sent under, `404` for an unknown job or a hash this chapter does not use, `409 not_accepting_pages` for a job past `downloading` (re-submit to start over), `413 request_too_large` over `SVR_MAX_PAGE_BYTES`. A client that retries an upload it is unsure about gets a `200`, not a duplicate.
- **`404` at any GET**: unknown `job_id`. Only reachable via a stale bookmark or a bug.
- **`409 not_ready` at manifest GET**: job exists but isn't `ready` yet. Response body is the current `JobStatus`. Frontend can re-subscribe to SSE.
- **`JobError` inside a terminal `failed` JobStatus**: pipeline errors. Rendered in `<ErrorCard>` with the `message`. The original design gave that card a "Retry" button that re-POSTed the URL; there is no retry button, per §4.9's no-auto-retry policy and §5.3.

**Two of these are raised by assembly.** A page with neither a cached prediction nor uploaded bytes reports `interrupted`, which is honest: nothing was decided about the chapter and re-submitting repairs it (§4.5). A submission whose page names collide by stem is refused at the negotiation with a `422 invalid_page_names` beside `too_many_pages`, so the worker-side re-check in `_page_specs` (which lands as `internal`) should never fire for a client that went through the API — it survives as defence in depth, and if it ever does fire, that particular `internal` is a contract drift between the two checks, not a server fault.

Not every code is a pipeline error. `interrupted` (§4.11) and `abandoned` (§4.16) are the system giving up on a job rather than a verdict about the chapter, which is why they are in `RETRYABLE_ERROR_CODES` and re-submitting rebuilds. `abandoned` used to be nearly unreachable in the UI by construction, the job being dropped precisely because nobody was still watching. The upload phase gives it a second, genuinely visible cause: a client that stops sending pages for `SVR_JOB_ABANDONED_SECONDS` has its job failed the same way (§4.16), and that client may well still be looking at the tab. The copy has to stay calm and point at re-submitting, because in both cases nothing about the chapter went wrong.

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

> **`allowed_hosts` in the sketch above is gone, along with eight more.** The
> pivot removed `SVR_ALLOWED_HOSTS` (there is no URL to check a host on, §4.10),
> `SVR_MANGAPLUS_LANGUAGE` and `SVR_MANGAPLUS_SECRET` (the connector), and
> `SVR_CATALOG_INDEX_TTL_SECONDS`, `SVR_CATALOGUE_TTL_SECONDS`,
> `SVR_CATALOGUE_WARM_ON_STARTUP`, `SVR_SEARCH_LIMIT`, `SVR_SEARCH_RATE_LIMIT`
> and `SVR_SEARCH_RATE_WINDOW_SECONDS` (the browse routes, §4.1). All nine are
> out of `apps/api/.env.example`; `SVR_MANGAPLUS_SECRET` was the one the worker
> also read, and it is out of `apps/worker/.env.example` too. None of them were
> in `.do/app.yaml`, so no deployed component was setting one and nothing has to
> be unset in the console.
>
> Note that `SVR_SEARCH_RATE_LIMIT` was the *browse* bucket only. Submission
> rate limiting (`SVR_SUBMIT_LIMIT` / `SVR_SUBMIT_WINDOW_SECONDS`), the queue
> depth cap and the body-size cap are untouched and still guard the queue —
> what reaches them is an upload negotiation instead of a URL.

**Three knobs the upload flow added or resized** (`svr_api/config.py`,
`apps/api/.env.example`):

* `SVR_MAX_PAGES_PER_CHAPTER` (400) bounds the page list one `POST` may declare.
  A long chapter is ~60 pages and a fat omnibus volume ~300, so this is clear of
  real content while bounding what a single request can commit the worker to.
* `SVR_MAX_PAGE_BYTES` (16 MiB) caps one page upload. A 2000x3000 scan is ~1-3 MB
  as JPEG or WebP and ~8 MB as a lossless PNG, so this accepts any real page and
  refuses an archive uploaded whole. It is a carve-out in the body-size
  middleware, matched on the request path because middleware runs before routing,
  and scoped so no other endpoint inherits the larger allowance. The upload
  handler re-checks the length it actually received, which is the only cap a
  chunked request without a `Content-Length` can be held to.
* `SVR_MAX_REQUEST_BYTES` rose from 64 KiB to **256 KiB**. The old value was sized
  for a `POST` carrying one URL, and that was right for what it guarded; the
  negotiation body is now the largest thing that is not a page, at roughly 120
  bytes per page descriptor plus filenames (a measured 400-page body runs to
  ~93 KB). At 64 KiB a long submission failed as `request_too_large`.

**`SVR_DETECTOR` and `SVR_MODEL_REVISION` are shared settings** (moved up from
the worker into `svr_api.config.StorageSettings`, 2026-08-27). Only the worker
*loads* a model, but the pair names the cross-user prediction-cache namespace
(§4.8), which the API must check at submit time to answer "which pages do you
need". One definition means the namespace the API checks and the one the
worker fills cannot drift. Every other model knob (device, upsample, NMS
values, weight distribution) stays worker-only; the API still never imports
torch.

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
| `model.name`       | when a worker claims the job       | Which detector was used. Null until then: the API loads no model and could only guess, and the worker's answer stays true if workers are upgraded mid-queue |
| `model.revision`   | when a worker claims the job       | The checkpoint identifier, else `"unknown"`. Lets us detect stale cache after a model bump |
| `model.device`     | when a worker claims the job       | Debug perf differences between runs              |
| `pipeline_version` | at submit                          | `importlib.metadata.version("svr")` — bump the `svr` package version whenever the manifest schema or postprocessing changes |
| `chapter`          | at submit, from `CreateChapterRequest.chapter` | Labels only (`series`, `chapter`, `title`, `filename`) so the status card can name what it is waiting on. **Replaces `source_url`**, which was removed from `JobStatus` with the upload flow: it recorded what created the job, and there is no longer a URL to record (§4.9). Nullable, because a `status.json` written before the pivot has no `chapter` and must keep loading. |

Everything above is persisted in `status.json` — no separate metadata file, since `JobStatus` already covers it. On cache hit, the frontend gets all this back in the POST response and can display "cached from 2 days ago (magi_v2 @ ab12cd3)" if it wants to.

### 4.16 Dropping jobs nobody is waiting for

A chapter costs minutes of the worker's only CPU. Opening one and closing it again used to cost the full chapter anyway, so a few abandoned chapters were enough to queue a real reader minutes behind work nobody wanted. Both halves of the fix key on one question: is a client still asking about this job?

**The interest signal.** The registry keeps `_last_interest[job_id]`, a monotonic timestamp bumped by the requests a live client already makes:

| Touch | When |
|---|---|
| `registry.create()` | at submit |
| `PUT /chapters/{id}/pages/{hash}` | every page the client uploads |
| `GET /jobs/{id}` | reader mount, via `recordChapterView` |
| `GET /jobs/{id}/events` | opening an SSE stream |
| SSE `subscribe()`'s `finally` | that stream closing |
| `GET /chapters/{id}/manifest` | the reader's poll, every 2.5s while incomplete |
| `GET /chapters/{id}/pages/{f}` | every page turn |

It is deliberately **not** a `JobStatus` field — routing a 2.5s poll through `registry.update()` would mean a Spaces PUT and an SSE broadcast per poll per reader.

Page fetches count because they happen *throughout* detection, not only after it: someone turning pages through a half-panelled chapter is the ordinary case rather than a finished one. That row is now a pre-pivot signal in practice. It used to be load-bearing — `_do_detect` awaited the in-flight page upload before publishing the **first** manifest, precisely so a reader opening the chapter early could fetch every image immediately — and the reasoning still holds for the chapters that have images in the bucket. For a job created after the pivot there are none to fetch (§4.8), so the presence signals that carry it are the manifest poll and the two held-open SSE streams below.

A **live SSE subscriber is presence in its own right**, whatever the timestamp says: the connection is held open for the whole wait, so a client parked on a stream touches nothing after subscribing and may legitimately wait out a deep queue. Only once that stream closes does the idle clock mean anything — which is why `subscribe()` touches on the way out too.

**Both pages that can be watching a job hold a stream.** The status card does (`job-status-card.tsx`), and so does the reader (`read.tsx`), which subscribes for the connection rather than the payload. Without the second one, a chapter being read while it fills in has only the iframe's 2.5s `setTimeout` speaking for it, and browsers throttle background-tab timers to roughly once a minute and stop them entirely in a frozen tab — so a reader that switched tabs could have its chapter dropped out from under it. An open connection needs no timer to keep ticking. `useJobEvents` closes the stream on a terminal state because an `EventSource` cannot distinguish a deliberate server close from a dropped connection and would otherwise reconnect every few seconds for the life of the tab.

Uploading counts as presence for the obvious reason: someone pushing bytes at the server is as present as someone reading, and a slow connection must not look like an empty room. It is also what makes the third row of the next table safe.

Three moments act on it, all against `SVR_JOB_ABANDONED_SECONDS` (45s):

| Moment | Where | Effect |
|---|---|---|
| Queued, not yet claimed | `GET /internal/jobs/next` | Skipped and failed as `abandoned`; the claim loop moves to the next job on a shared deadline |
| Claimed and running | `POST /internal/jobs/{id}/status` | The response carries the drop verdict; the worker unwinds at its next stage boundary |
| Collecting uploads (`downloading`) | `registry.abandon_idle_uploads`, on the reap loop | Failed as `abandoned`. Nothing else would ever finish it: no worker owns the job, so the stale reaper does not look at it (§4.11), and a non-terminal job is still a cache hit that a returning reader could not get past |

The third is the mirror of the first two rather than a special case. A job in `downloading` is waiting on `PUT`s from a browser, and every `PUT` touches it, so silence there means the tab was closed, the archive was too big for the connection, or the person changed their mind. `abandoned` rather than `interrupted` is the honest code: nothing broke, and it is retryable, so re-submitting the chapter picks it back up (§4.11).

The second is the only way to reach a *running* job: workers have no ingress (§2), so there is nowhere to push a cancellation to and the status response is the whole channel. `svr_worker.pipeline` checks it at the *start* of assembly and after each detection batch, raising `JobAbandonedError` to unwind without reporting `ready`. Granularity is therefore one batch, and the check costs nothing extra on the wire. The first of those two used to sit after the download instead, which was the right end of a stage that cost minutes; assembly costs seconds, so the question worth asking moved to the front — there is no point assembling a chapter to find out afterwards that nobody wants it (§4.5). A job dropped during assembly is still in `queued`, not `detecting` (§4.3). Per-page heartbeats deliberately ignore their answer — those fire from a detector thread, and raising there would propagate into model code mid-forward-pass.

Once a job carries `abandoned`, further worker pushes are answered with the same verdict rather than applied, so in-flight heartbeats cannot mutate a terminal job and a late `ready` cannot resurrect a half-detected chapter. That guard is scoped to `abandoned` on purpose: a job the reaper gave up on as `interrupted` (§4.11) whose worker turns out to be alive should still be allowed to finish.

The claim-time skip is self-targeting. A queued job can only go idle by waiting longer than the threshold, which only happens when the queue is already deep — on an idle system nothing changes. The upload sweep has no such property and does not need one: its clock is the client's own silence, not contention, so it fires on an empty system too. That is the point of it.

**Coming back is not the same as starting over.** A dropped chapter that published a manifest keeps everything it produced; re-submitting resumes it (§4.17) instead of rebuilding. Only a chapter that never published is discarded, because there is nothing to resume from.

### 4.17 Two lanes: first batches outrank the rest

What a reader waits for is the *first* detection batch — the chapter opens on it and fills in underneath them afterwards (§4.5). So the scarce resource is first batches, not chapters, and running one chapter to completion before starting the next is the wrong order: a second reader arriving mid-chapter waits out every remaining batch of the first before their own chapter even opens.

`InMemoryQueue` therefore has two lanes and `claim` drains `fresh` before `continuations`. Both share one condition variable, so a waiter parked on an empty queue wakes for work in either and decides which to take when it wakes.

**When a hand-off happens.** On a batch-boundary report, `POST /internal/jobs/{id}/status` answers `hand_off` (§4.16) if all of the following hold:

- the report is a genuine batch boundary — `JobStatusUpdate.is_batch_boundary()`, which requires an explicitly-sent counter and *no* state transition. A mid-batch heartbeat leaves the stored counter showing the last completed batch, and a resumed chapter opens its phase by announcing the batches it inherited; both would otherwise read as "I just finished one";
- it was not the last batch, since `ready` is what comes next;
- **`queue.fresh_depth() > 0`.** A hand-off costs the next worker a scratch rebuild, so it has to buy something. Gating on real waiting work is what keeps an uncontended chapter from paying for nothing;
- the job is under `SVR_MAX_HANDOFFS_PER_JOB`. Without a cap, a steady arrival of fresh work displaces one chapter forever and it sits half-panelled under a reader who is still there.

**Resuming.** A continuation carries `QueuedJob.resume=True` and nothing else — no cursor. It runs the *same* assembly stage a fresh job runs (§4.5) and derives what is left by counting the leading batches whose predictions came back with the pages. Batches run in order and a batch's predictions are uploaded *before* it is announced, so what is present is always a prefix; a half-written batch is redone whole, or the pages it never reached would stay pending forever. That makes a continuation idempotent and safe to run twice.

This used to be a separate code path, `_restore_scratch`, which pulled `jobs/{id}/pages/` and `jobs/{id}/preds/` down wholesale — and the note here said pointedly that *both* had to come back, because restoring pages alone would rebuild the manifest with every earlier batch marked pending and walk the reader back to the start of the chapter they are in the middle of. That requirement is unchanged; what changed is where the predictions come from. They are mirrored into the cross-user cache as each batch completes (§4.9), so ordinary assembly finds them and the second code path stopped earning its existence. A pre-pivot chapter is the exception and still restores the old way (`_restore_legacy_chapter`), because nothing ever hashed its pages and the cache cannot answer for them.

Reconstructing from storage rather than keeping scratch alive across the hand-off is what lets *any* worker take *any* continuation, which is also the property a second `ml-worker` instance would need. It costs seconds against a batch that costs tens of them, and only when a hand-off actually happened.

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
| Package mgr   | ~~Bun~~ → **npm**            | `package-lock.json` is what is committed; the Bun choice did not survive contact |

### 5.2 Routes

> **The sketch below is the original two-route design.** There are five routes now
> and no `manifestLoader`: the reader iframe fetches the manifest itself and
> `read.tsx` only reads the page images out of IndexedDB before mounting it
> (§5.7). `apps/web/src/main.tsx` is the real list; the bullets under the sketch
> are kept current.

```tsx
const router = createBrowserRouter([
  { path: "/",              element: <HomePage /> },
  { path: "/read/:jobId",   element: <ReaderPage />, loader: manifestLoader },
]);
```

- `/` — **whichever of two pages you have earned.** With at least one folder connected it renders the same shelf as `/library`, because on a device with a library the shelf is the answer to "what now" and opening a loose file is demoted to a line inside it. With none connected it is the first-run page it has always been: the logo, the open-a-chapter card, recent chapters, and the status card when a job is running. Nothing renders until the source list answers, since guessing wrong for a frame changes the shape of the page under someone already reaching for it. This line used to describe a URL input; that went with the pivot (§4.10) and what stands in its place is a file picker plus a drop target (§5.3).
- `/library` — the shelf itself: one connected folder's series grid, the panel that connects, reconnects and forgets folders, and the rescan control (§5.10, §5.11). It exists as a route of its own so there is somewhere to send a reader who has no library yet, and somewhere for a series page to go back to.
- `/library/:sourceId/:seriesKey` — one series: its cover, whatever `series.json` says about it, and its chapters in reading order. `seriesKey` is the series' root-relative path, URL-encoded, so it survives the `/` in a nested folder name.
- `/read/:jobId` — mounts the existing reader in an iframe (§5.7), after reading the chapter's page images out of IndexedDB (§5.9).
- `/tutorial` — the same reader against a manifest bundled in the app. Not in the original two-route design; it needs no job and no local pages, which is what makes it the one thing on the site a first-time visitor can read without a file of their own.

### 5.3 The open-a-chapter state machine

> **Replaced, not amended.** What stood here was a five-state machine with one
> `submitting` edge: the user pasted a URL, `POST /chapters` answered `400` or a
> job id, and everything after that was the server's business. Three of the four
> phases below now happen before the server has heard of the chapter at all, so
> patching the old graph would have produced something true of neither design.
> The one below is what `apps/web/src/hooks/use-open-chapter.ts` implements.
>
> The two obligations this callout recorded as owed by a client that did not yet
> exist are both met, and by construction rather than by care:
>
> * **Page names must be distinct by stem**, and must be plain basenames (§4.1,
>   §4.12). The client does not pass archive paths through. It *generates* each
>   page's name as its zero-padded reading-order index plus the original
>   extension — `0001.jpg` — so `ch1/001.jpg` loses its separator and `001.jpg`
>   beside `001.png` stops colliding, without a rename step the user has to
>   understand. The server-side check stays as the contract for any other
>   client.
> * **The client supplies the page images**, and does (§5.9, §4.8).

**It is no longer only the home page's**, which is why this section is no longer
called "Home page state machine". A chapter clicked on a library shelf
runs the same machine (`useOpenChapter` has two entry points into one `run`),
because from the hashing onwards the two are identical — they differ only in
where the bytes come from and in how much is known about the chapter before it
is opened. The library way has a shortcut in front of it and a write after it,
both described in §5.11. Everything below is common to both.

The implemented machine. `unpacking` and `submitting` share one card of their
own; `sending` and `waiting` are both `JobStatusCard`, mounted the moment a job
id exists and left mounted across the transition. So the SSE stream is open from
before the first byte is uploaded, which is also what keeps a long upload from
being judged abandoned while it runs (§4.16):

```
idle
  │  user picks a CBZ, a folder, or drops either
  │
  │  ── or clicks a chapter on a shelf, which asks first whether
  │     it can be reopened exactly as it stands (§5.11):
  │     if it can ──►  opening  ──►  navigate("/read/:jobId")
  ▼
unpacking              ← in this browser: zip entries, SHA-256, dimensions
  │                      (n/total counter — a long chapter takes real time)
  ├─ unreadable ──►  error card + the picker again (never reaches the server)
  ▼
submitting             ← POST /chapters  {chapter labels, ordered page list}
  │
  ├─ 4xx  ──►  error card + the picker again (§4.12)
  │
  └─ 200/202 ──►  pages saved to IndexedDB (§5.9), THEN:
                    │
       needed_pages ─┼─ non-empty ──►  sending  ← PUT per page, 4 at a time
                     │                    │  409 mid-flight = an ordinary
                     │                    │  finish: another tab got there
                     └─ empty ────────────┤
                                          ▼
                                        waiting     ← SSE, status card visible
                                          │
                                          ├─ ready, or first batch done
                                          │     ──►  navigate("/read/:jobId")
                                          │
                                          └─ state=failed  ──►  error card
                                                              (terminal, no retry)
```

Three details of that graph are load-bearing rather than incidental:

- **The save to IndexedDB happens before the upload, not after it.** These bytes
  are the only copy the reader will ever have, and for a cache-answered page the
  only copy anywhere (§4.8), so they must survive a tab closed halfway through
  sending. A failed save is caught and ignored: private browsing or a full quota
  costs the user the ability to *reopen* the chapter later, not the ability to
  read it now, so it is not worth refusing the chapter over.
- **A page upload is retried exactly once, and only on 5xx or 429.** The endpoint
  is idempotent (§4.1), and a dropped connection part-way through a 60-page
  chapter is the common failure. A refusal the server meant — a bad hash, a page
  over `SVR_MAX_PAGE_BYTES` — is not retried into the same answer twice.
- **Navigation happens on the first detection batch, not on `ready`.** That is
  §4.3a's whole point and it is `isOpenable` in `lib/api.ts` — one rule shared
  by the status card's navigation and the shelf's fast path
  (`lib/library/reading.ts`). Openable means `ready`, or `detecting` with a
  published batch; the state check matters because a *failed* job keeps the
  batches it published before dying, and counting batches alone would navigate
  into a manifest route that answers 409 for failed jobs. A failed chapter is
  re-opened by resubmitting, never by navigating to it — and `/read` itself
  pre-flights the job so a stale link to a failed chapter renders the API's own
  explanation with a way back, instead of the raw 409.

**No in-app retry.** Per §4.9, the frontend does not offer a retry button. The error card renders `error.code` + `error.message` and hints that the operator should check the job's `error.log`. Opening the same file again produces the same content-derived job id and gets the cached failed status straight back — same result, no wasted CPU. This last sentence used to say "pastes the same URL again in the input field"; the mechanism changed, the outcome did not.

### 5.4 Home page component tree

> **The sketch below is the original design and no longer matches
> `apps/web/src/routes/home.tsx`.** `<UrlForm>` went with the pivot (§4.10) and
> `<OpenChapter>` stands where it stood: a file picker, a folder picker and a
> drop target, which produce a `ChapterSource` and nothing else — it reads no
> bytes itself. `<ComingSoon>`, the placeholder that occupied the slot for one
> increment, is gone with it.
>
> It is also only half the page now. `<HomePage>` branches on whether any folder
> is connected (§5.2); the tree drawn here is the first-run half, and the other
> half is `<LibraryView>`, the same component `/library` renders.
>
> The rest of the tree is as drawn, with one card on stage at a time chosen by
> the phase in §5.3: `<PreparingCard>` while unpacking, then `<JobStatusCard>`
> for both `sending` and `waiting`, then `<ErrorCard>` on a job failure or a
> plainer inline card for a file that could not be opened at all. Those two
> failures are kept apart deliberately — a job error carries a `JobError` and a
> job id worth quoting to an operator, and "that is not a CBZ" carries neither.
> Read the route for the real tree.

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

- **Message line**: `status.message`. The server owns the wording — the frontend never composes strings from state codes. **One exception, and it is the pivot's doing:** while this browser is still sending pages, the card shows its own line instead. See below.
- **Progress bar**: only rendered when there is a count to show. Uses shadcn `<Progress>`.
- **Stage breadcrumb**: hardcoded ordered list `[downloading, detecting, ready]`. Icon by current `state`: past = `✓`, current = spinner, future = empty circle. The sketch's "Fetching chapter" / "Downloading pages" wording is pre-pivot: `downloading` now means the browser is *uploading* pages (§4.3), and the card labels the step **"Sending pages"** accordingly. The server's own message for that state reads "Waiting for N of M pages…", which is the same fact from the other end of the wire.

**The upload phase is the one thing the job's status cannot narrate.** During it the
server is waiting on bytes it has not been given, so its progress counter is a count of
what has *arrived*, updated only when a `PUT` completes, and it has no idea how many are
in flight or how large they are. The uploader does. So `JobStatusCard` takes an optional
`upload={done,total}` prop, and while it is set the card prefers it for the message line
and the progress bar, and pins the breadcrumb to `downloading` whatever the job has said
so far — the first SSE frame may not have arrived at all yet, and the breadcrumb would
otherwise show a chapter with nothing happening to it. Passing `null` hands narration
back to the server, which is what the caller does once the last page lands.

This is a deliberate narrow hole in "the server owns the wording", not a drift away from
it. The rule exists so the frontend never *infers* prose from a state code; here the
frontend is reporting something only it can observe.

**Cache-hit UX:** if `POST` returns `200` with `state=ready`, we can skip rendering the card entirely and navigate immediately. Small quality-of-life win. Not implemented: the card is mounted for every open and the `ready` status arrives on the SSE stream a moment later, which navigates. Worth having, worth almost nothing.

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

**Serving the reader assets** from `apps/web`: the vanilla reader files live at `apps/web/public/reader/{reader.html,reader.css,reader.js,scroll.js}` — moved from the old root-level `web/` folder. Because Vite serves `public/` verbatim, `/reader/reader.html` is available in both dev and prod. Single source of truth, no symlink to maintain.

**Manifest `pages_base` gotcha:** the reader used to construct every image URL as `${pages_base}/${page.image}`. Since `pages_base` is relative to `reader.html`'s origin, and the reader is served from `/reader/…` but images live at `/chapters/{id}/pages/…`, the API rewrites `pages_base` to the absolute path when serving the manifest. That rewrite is still there and still load-bearing — for pre-pivot chapters, which are the only ones the page route can answer for (§4.8).

**Where a page's image comes from now.** `reader.js` funnels all three call sites — the
current page, the preloader, and the page-turn ghosts — through one `pageSrc(page)`,
which prefers `state.localPages[page.image]` and falls back to
`${pages_base}/${page.image}`. `state.localPages` is filled by a `postMessage` from the
embedding app, `{type: "svr-reader-pages", urls}`, origin-checked like the existing
`svr-reader-cmd` channel. The fallback is not a safety net that will never fire: it is
the live path for `svr-reader serve` and for the bundled demo chapter at `/tutorial`,
neither of which has an app holding pages for it. Both were left working untouched, which
is why the local map is an override rather than a replacement.

**The `local=1` flag exists because the message can arrive too late.** `read.tsx` looks
the chapter up in IndexedDB *before* mounting the iframe, and appends `local=1` to the
reader URL only when it actually holds pages. The reader then awaits the message before
its first render. Without that gate, boot would race: the manifest usually wins, the
reader paints a screenful of images from a `pages_base` that 404s, and the real sources
arrive a beat later. There is an 8-second escape hatch, on the reasoning that a parent
which never answers should end at "these pages would not load", which is recoverable and
explains itself, rather than at a reader stuck on "loading…" forever.

**A page that will not load is reported back up.** The manifest cannot express it — the
reader only finds out when an `<img>` fails — so the reader emits a `missing` reader
event and `read.tsx` shows an overlay saying the chapter's images are not on this device.
This is the expected end of a post-pivot chapter's life rather than a fault: a link
shared with someone else, a different browser, or a chapter aged out of the LRU (§5.9)
all land here, and none of them is something the server could have prevented by keeping
the bytes, because keeping them is the thing the pivot ruled out.

**A webtoon scrolls.** `read.tsx` adds `scroll=1` when the stored chapter is marked as a
webtoon (§5.9). The flag comes from the browser because only the browser saw what was
opened; the API and the manifest know nothing about it. The reader then shows the pages
as one strip without gaps (`public/reader/scroll.js`) and hides everything that turns
pages or steps through panels. Text is covered until its middle rises above 65% of the
screen height, and stays uncovered after that. All text is covered, including text
outside every panel, which the panel view leaves alone because it has no turn in the
sequence (§4.2). `skip` is ignored: a piece of a strip with one panel is not filler.
Pages still being detected are blurred, and are shown plainly if detection stops.
Progress is stored in the same entry as for pages, plus the position in the strip.

**Trade-offs of the iframe:**
- ✅ Zero port work; reader keeps evolving as vanilla JS.
- ✅ No React state pollution — keyboard handlers, resize listeners, etc. all scoped to the iframe.
- ⚠️ No shared header/nav between home shell and reader. That's actually fine for our UX — the reader is meant to be immersive.
- ⚠️ Can't easily overlay React UI (settings modal, back button) on the reader. The predicted solution is the one that was taken: there is a post-message contract in both directions (`svr-reader-cmd` and `svr-reader-pages` in, reader events out), and React draws over the iframe where it has to — the Home chip in the letterbox space, and the "not on this device" overlay. No React port was needed.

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

### 5.9 Opening a file, and where its pages live

Not in the original design, because in the original design the server fetched the
pages and the browser only ever asked for them. After the pivot the browser is the
only participant that holds a chapter's images (§4.8), so three concerns that used
to be the connector's are now the frontend's: reading the container, deciding what
the chapter is called, and keeping the images somewhere the reader can reach them.

**Reading the container.** A chapter arrives as a CBZ or as a folder of images, by
picker or by drop, and both reduce to the same list of pages in reading order
(`lib/chapter-source.ts`). CBR, PDF and EPUB are refused by name rather than
half-attempted. There is no zip dependency: `lib/zip.ts` reads the central
directory at the end of the file and pulls entries out one at a time through a
`ByteSource` (`lib/byte-source.ts`, `{size, bytes(start, end)}`), so a 400 MB
archive is never held in memory whole. The primitive is what a local `Blob` and
a ranged HTTP fetch have in common, which is how the same reader will serve
cloud sources; reading one named entry costs four small ranged reads (tail
scan, central directory, local header, the entry itself). Two compression
methods cover every comic archive in practice — STORED, and DEFLATE via the
platform's `DecompressionStream`. ZIP64, encryption and anything else are refused by
name, on the reasoning that a reader that produces garbage is worse than one that
says what it cannot open. Junk is skipped (`__MACOSX/`, dotfiles, `Thumbs.db`,
zero-length entries) and the survivors are sorted naturally, so page 9 precedes page
10.

**A webtoon is cut again.** Webtoon sites cut one long drawing into images at a fixed
height, through panels and balloons, so the detector sees halves of both. While the
images are measured, the last rows of each are compared with the first rows of the next
(`lib/webtoon.ts`): if the drawing carries on in one pair in five, or if half the images
are far taller than wide, the chapter is a webtoon. Its images are then joined and cut
only where nothing is drawn (`lib/webtoon-cut.ts`). A scene without a gap stays one
tall piece, which the worker's sliding window handles (§4.8), up to the size a canvas
can hold. Three things follow:

* The pieces are the pages from there on: they are what is hashed, uploaded, stored
  and read. The images that were opened are not kept.
* They are JPEGs written by the browser, and browsers don't write identical ones. The
  same episode opened in Chrome and in Safari can therefore be two jobs, detected
  twice. Within one browser the cache works as usual.
* An episode cut only at blank gaps to begin with is not recognised, and opens as pages.

**What the chapter is called.** `ComicInfo.xml` wins where it has an answer, field by
field, over a Kavita-style parse of the file or folder name (`lib/chapter-meta.ts`).
The filename parse strips `(...)` and `[...]` scanlation groups, keeps `{...}` because
libraries use it to tell two same-named series apart, drops volume markers, and finds
a chapter number by `chapter`/`ch.`/`c`/`#`/a bare trailing number, including decimals
and merged ranges. None of this is load-bearing: nothing downstream keys on it, since
the job is named by its page hashes (§4.9), so a name that parses oddly costs a wrong
caption in "recently viewed" and nothing else.

**Hashing and naming.** Each page is hashed with `crypto.subtle` over its raw bytes
and measured by decoding it once — the wire wants dimensions (§4.2) and the client
is the only participant that ever decodes the image, since the API imports no image
library and the worker sees a page only if the cache could not answer it. Names are generated, not
carried over from the archive: see §5.3 for why that is what meets the server's
uniqueness contract. One deployment consequence: Web Crypto is withheld from insecure
origins, so opening a file needs https or localhost. That is checked for and named,
because the alternative is an unreadable error about `digest` of undefined.

**Where the pages live.** IndexedDB, database `svr:chapters` (`lib/chapter-store.ts`):
a `chapters` store keyed by job id holding `{meta, names, webtoon, opened_at}`, and a `pages`
store keyed `${job_id}/${name}`, so one chapter's pages are a contiguous key range and
a bulk read or delete needs no second index. The write happens before the upload, for
the reason in §5.3. `read.tsx` reads them back, turns each into a blob URL, revokes
them on unmount, and touches the chapter so that reading it is what keeps it alive.

**Eviction is capped at 10 chapters, least-recently-opened first.** A chapter is tens
to hundreds of megabytes, and the alternative to a cap is a quota error arriving
silently, mid-upload, on whichever chapter happened to be next. The cap is the reason
the reader needs the "not on this device" path at all (§5.7): an evicted chapter's
`/read/:jobId` URL still resolves, its manifest still serves, and its panel geometry
is still cached server-side forever — only the images are gone, and only from here.

### 5.10 Sources, and the boundary they must not cross

§5.9 opens one file at a time, which is the whole app for someone with a chapter
to hand and no shelf. A library is the other case: a folder of a few hundred
series that someone already keeps for Komga or Kavita, connected once and read
from repeatedly. Nothing about that changes what the server does — it is the
same negotiation, the same uploads, the same jobs — so everything in this
section and the next lives in the browser.

**What a source is.** `LibrarySource` (`lib/library/types.ts`) answers four
questions and no others: the series on the shelf, the chapters under one of
them, the bytes at a path, and the pages of a folder chapter. `openFile` returns
a `ByteSource` (§5.9) rather than a `Blob`, which is what lets a cover come out
of a 400 MB CBZ as four small reads instead of a download. A source also
declares up front what it can do — `persistent` (survives a reload),
`needsGesture` (reconnecting takes a click), `ranged` — so a screen can say so
in words rather than let the user discover it at the point of failure.

Anything a provider does that is not one of those four questions stays off that
interface. `status()` and `reconnect()` live on `ConnectedSource`, which extends
it, and only the screens that manage shelves ask for that wider type: the folder
panel, the shelf header, the series page's Reconnect. The read path takes plain
`LibrarySource` and so cannot reach a permission prompt or a sign-in from a
screen that is only trying to open a chapter.

Those two were on `LocalSource` alone while there was one provider, on the
reasoning that signing in to a remote source is nothing like re-granting a
directory permission. That is still true of what they *do* — a folder calls
`requestPermission`, a Drive asks Google for a token — and it is still the reason
they are kept off the read path. What retired the narrower placement is that the
two turned out to have the same *shape*: a status to show and a button to press.
One Reconnect affordance now serves both without knowing which it is holding
(`connectedSource` in `lib/library/index.ts`), and a provider-shaped
implementation sits behind it.

**Paths are the identity.** A key is the path from the source root down,
`/`-joined and NFC-normalised (`lib/library/paths.ts`). The normalisation is the
part that matters and is not decoration: macOS hands out decomposed filenames
and Drive hands out composed ones, so the same shelf read through two providers
would otherwise produce two catalogues that never line up. It is also why the
local provider matches names from a listing rather than re-deriving them —
`getFileHandle("Bokurano")` misses a decomposed name on disk.

**The local provider has two tiers, not two providers.** Chromium hands out a
`FileSystemDirectoryHandle`, which is structured-cloneable and therefore
storable in IndexedDB, so the library is still there tomorrow. The handle comes
back after a reload but the permission does not: the source is probed with
`queryPermission` on mount and re-granted with `requestPermission`, which must
be called from a user gesture — hence `needsGesture: true` even on the
persistent tier. Firefox and Safari have no such API at all, so the fallback is
a directory `<input>` (`webkitdirectory`), which yields a `File[]` good for
exactly this session and held in a module-level `Map` keyed by source id. Both
tiers read the same shelf with the same layout, so the difference surfaces as a
capability and a status rather than as a second code path above them.

The session tier is more useful than it sounds, because the *catalogue* is
persisted for both. A Safari user who reloads still has their shelf: the series
grid, the covers and the read state all come out of IndexedDB. What they have
lost is the ability to read bytes, so browsing works and opening a chapter says
so and offers the picker. A re-pick is matched to the source it belongs to by
the root folder's name, which is the only identity the browser offers for a
directory picked this way; the failure that risks is two shelves both called
`Comics` being treated as one, and it shows up as a scan rewriting the catalogue
rather than as anything lost.

Neither tier watches the folder. The catalogue is only ever as fresh as the last
scan, which is why the scan reconciles rather than rebuilds (§5.11).

**The Drive provider is the same shelf over a different transport.**
`lib/library/gdrive.ts` answers the same four questions against a folder in
someone's Google Drive, and every request it makes goes from the user's tab to
`googleapis.com`. That is possible at all because Drive's API serves CORS
headers for browser requests; a source that could only be reached from a server
would not get a provider here at all, for the reason in the rule below.

*The token.* `lib/library/gdrive-auth.ts` loads Google Identity Services on
demand — most visits never touch Drive, and someone reading a file they dropped
on the page should not pay for a third-party script, or appear in Google's logs,
to do it — and asks it for an access token. The token is held in a module
variable and nowhere else: not in localStorage, not in IndexedDB, not on the
source record, and never sent to Vanga's API. (The source record does hold one
piece of account knowledge beside the folder id: `config.account`, the email
the grant was made under, captured from `drive/v3/about` at connect time. It is
a hint, not a credential — passed back to Google as `login_hint` so the silent
path can answer for someone signed into six accounts instead of degrading to
the account chooser — and like everything else in the catalogue it never
reaches Vanga's API.) The token is treated as expired a minute early so a read
cannot start with a token that dies mid-flight. Concurrent askers share one
in-flight request, because a cover grid wanting several covers at the same
moment must not open two consent popups side by side.

Nothing asks on page load. Browsing a shelf out of the catalogue needs no
token, so `status()` is derived from cached knowledge (a configured source with
a folder id reads `ready`; only a recorded auth failure this visit moves it to
`needs-permission`), and the first token of a visit is requested at the moment
bytes are actually wanted — a cover miss, a rescan, an opened chapter. A warm
shelf makes zero requests to Google. There are two ways of asking, and the
difference is which screen is asking. `prompt: ""` is silent: it answers out of
the grant the user already gave and fails without showing anything, and a
failure is remembered for the visit so two hundred missing covers cost one
refusal, not two hundred. The interactive path passes no prompt and lets Google
decide — account chooser, consent, or nothing — and is only ever reached from a
click, because a browser blocks a popup opened from anywhere else. So a Drive source is `persistent`
(the folder id is in the source record, so the shelf is there tomorrow) and
`needsGesture` (the token is not), which is the same capability pair the
Chromium local tier has, arrived at from a different mechanism.

*What a failure means.* `send()` retries twice at most and along two different
axes: one silent re-grant on a `401`, which is a token that expired or a grant
withdrawn from another tab, and one backoff on `403`/`429`/`5xx`, because Drive
answers `403` for its own rate limits as well as for a file the grant does not
cover and the two are only told apart by trying. What survives that is turned into
a `SourceUnavailableError` carrying `needs-permission` or `disconnected`, which is
what routes it to the Reconnect affordance the local provider already had. A `404`
is deliberately *not* one of those: it is about this one file, the way a local file
that moved is, so it stays an ordinary error rather than accusing the grant. This
is what makes a token lapsing mid-chapter recoverable — the open path shows
sign-in, and the chapter resumes from where it stopped, with no Drive-specific
code in it.

*Paths, and the id underneath them.* Drive addresses files by id and the catalogue
keys them by path (§5.11), so this provider carries the mapping the local one does
not need. A path is built from names on the way down, NFC and `/`-joined like every
other provider's, and turned back into an id by listing each folder along it. Both
the listings and the resolved folder ids are memoised per source for the life of
the tab, keyed by source id at module level rather than on the source object,
because a source instance is rebuilt on every render that needs one. A shelf is two
levels deep, so a cold lookup is at most two listings and a warm one is none; a
scan clears the memo first, since a scan is the one moment the shelf is meant to be
re-read rather than remembered. The listings are capped and evicted oldest-first,
so a shelf of tens of thousands of folders cannot fill the tab with listings
nothing will look at again.

None of that is persisted, and the rejected alternative is worth recording because
storing it looks like the obvious optimisation. A path→id map in the source record
would save exactly one listing of the root per session — every deeper lookup needs
its parent listed anyway, to know the file is still there and how big it is — while
costing a copy of the shelf's shape, a second structure to keep in step with the
catalogue, and a class of bug where a file moved in Drive resolves to a stale id. A
walk that is always right beats a cache that is usually right and saves one request.

*The scope, and how a folder is pointed at.* What ships is `drive.file` plus
Google's Picker. `drive.file` is a **non-sensitive** scope: it grants access to
nothing but what the user picked through the Picker, so a user hands Vanga one
folder rather than their whole Drive, and a public launch needs no verification
review from Google at all. `pickDriveFolder` opens a `DocsView(ViewId.FOLDERS)`
with folder selection enabled, in a `PickerBuilder` carrying the token, the Picker
developer key and the app id; it resolves to `{id, name}`, or to `null` when the
user closed the chooser, which is an answer rather than a failure. It takes the
interactive token *before* loading the Picker script, because asking Google for a
token is the step that opens a popup and it stands the best chance while the click
is still fresh — the Picker itself is an overlay, so the load in front of it costs
only time. The same transient-activation caveat applies as everywhere else in that
file: a browser that has forgotten the gesture blocks the popup, and the user sees
the failure and clicks again.

All of that rested on one thing that had to be measured rather than reasoned about:
whether picking a *folder* under `drive.file` extends the grant to everything
underneath it, subfolders included. It does. Measured **2026-08-30** with a
throwaway harness that signed in under `drive.file`, picked a folder through a
Picker carrying `setAppId`, then listed the picked folder's children, listed a
*subfolder's* children, and made a ranged `alt=media` read (`Range: bytes=0-99`) of
a file two levels down — rows, rows, and a `206`. The middle two are the
load-bearing ones. A Vanga library is Series/Chapter, two levels deep, so **one
pick is one library**, not one pick per series. The harness was deliberately
never committed.

The grant is registered with Google against the app rather than against the token,
so it outlives the tab that made it: a folder picked in one session is still
readable by the next session's token. That is why reconnect did not have to change
shape — a Drive source that has lost its token needs a re-sign-in, never a re-pick,
and the stored folder id keeps working.

*What this replaced, and what can restore it.* Until 2026-08-30 the answer was
`drive.readonly` plus a folder link the user pastes, and that was the right answer
while the recursion question was open: `drive.readonly` is the only combination
under which a folder id merely *typed* into a box can be listed at all, and listing
a folder recursively is the whole feature. What retired it is the measurement above,
not a change of mind — `drive.readonly` can read every file in the Drive, and being
a restricted scope it would have meant Google's verification review including a
security assessment. Both answers stayed constants rather than branches
(`GDRIVE_SCOPE`, `FOLDER_ACQUISITION`) precisely so the flip would be small, and
they remain the way back: `parseDriveFolderLink` and the paste-a-link form in
`source-sheet.tsx` are both still there, dead while `FOLDER_ACQUISITION` is
`"picker"`, kept because a parser is the tedious half of that path and Google's
Picker behaviour is not ours to guarantee.

*What the connect card may claim.* Under `drive.file` the true statement is a
*scope* claim, not a permission one: Vanga can see the folder you picked and
nothing else in the Drive. The copy deliberately does not say "read-only", which
is what it said under `drive.readonly`, because `drive.file` is a read-write scope
that happens to be pointed at one folder — a promise the scope does not make is not
ours to make. What it says instead is that whichever account is chosen is the one
Vanga reads with, that Google shows the user their own Drive to choose one folder
from, that the folder is all Vanga is given, that Vanga reads it from this browser
only, and where to take the access back.

*Three build-time constants, all public.* `GDRIVE_CLIENT_ID`, `GDRIVE_API_KEY` (the
Picker developer key) and `GDRIVE_APP_ID` (the Cloud project number) sit in the
source beside the PostHog key (`lib/analytics.ts`) rather than in env vars, for the
same reason — a browser OAuth client id is a public value that ships in the bundle
anyway, an API key with no secret in it is the kind of value protected by
restricting where it may be spent rather than by being hidden, and a project number
is not a credential at all, so the indirection
buys nothing and `apps/web` has no env plumbing to put it in. `GDRIVE_APP_ID` is the
load-bearing odd one: it is what makes a Picker grant register against *this* app,
and a Picker built without it opens, picks, and grants nothing, which then looks
like a scope problem rather than a missing line. `isDriveConfigured()` therefore
checks all three for a `REPLACE_ME` prefix, and a fork that has filled in only some
of them gets "Drive support needs configuration" rather than an `invalid_client`
page or a chooser that silently grants nothing. Setting the three up is in
`docs/deployment.md`.

**Following someone else's conventions.** The scan invents no layout
(`lib/library/komga.ts`). Series are folders; chapters are the `.cbz`/`.zip`
archives and the image folders inside them; the series' picture is a file whose
stem is `cover`, `folder`, `poster` or `default`; `series.json` is read for a
name, description, publisher and status, in Mylar's nested `metadata` shape or
flat; `ComicInfo.xml` inside an archive still outranks all of it (§5.9); entries
sort naturally so page 9 precedes page 10. Junk is skipped by §5.9's rules plus
`@eaDir`, Synology's per-folder thumbnail cache, which an archive never contains
and a NAS-hosted shelf always does. The junk check runs on *every* path segment
rather than the filename, because `@eaDir` sits between a series and its pages. A
folder counts as a chapter only if it has images directly in it; a folder of
folders is a series someone nested, and guessing otherwise would flatten it into
one enormous chapter. All of it is guesswork over filenames, so all of it fails
soft: an unrecognised name is skipped, a malformed `series.json` is ignored, and
the scan carries on.

Deliberately not honoured: CBR, PDF and EPUB, which are refused by name for the
reason in §5.9 — a reader that produces garbage is worse than one that says what
it cannot open — and read lists, which the scan does not look for at all; the
catalogue has one ordering, the chapters of a series in reading order, and a
second ordering that crosses series would need a store and a screen of its own.
A shelf containing either lists what it can and skips the rest, silently, which
is the right behaviour for a scan but does mean a `.cbr`-only series simply does
not appear.

Both providers apply those rules from the same module, which is what makes a
shelf synced to Drive and the same shelf on disk reconcile to the same catalogue
rows. Drive drops one further class of its own, once, where it lists: Google's
native document types — a Doc, a Sheet, a shortcut — which have an entry and a
name but no bytes to read.

**The boundary, stated as a rule.** Which folders are connected, what is on
them, their covers, their read state, and the credential a remote provider reads
with — today the Drive access token — all live in the browser. Opening a chapter from a shelf tells the server
exactly what opening a dropped file tells it: the page hashes it has not seen
before, the bytes of the ones it asks for, and the `ChapterMeta` labels (§4.15)
— which for a shelf open means the series folder's name and the chapter file's
own basename, not its path. What the server never learns is the *shelf*: not
which source a chapter came from, not where it sits in a tree, not what else is
on it. No route it exposes takes a source id or a path, so there is nothing on
the server to point at a library with.

> **The first "fix" anyone will reach for is the one that must not be built.**
> A cloud provider now exists (Google Drive, above), and the first thing a cloud
> provider meets is CORS. The obvious repair is an API route that takes a file id
> the user named and fetches the bytes server-side. **Do not build it.** That is
> exactly the fact pattern §4.10 records from *VCAST v RTI*: a service that
> reproduces content on a user's instruction is making that reproduction itself,
> and forfeits both the user's private-copying exception and the hosting safe
> harbours. It does not matter that the user owns the file, that the route is
> behind auth, or that it is "just for dev" — what the analysis turns on is
> which party fetched, and a proxy makes that party us. A provider fetches from
> the browser, with the user's own credentials, or it does not ship. If a source
> cannot be reached that way, the honest answer is that Vanga does not support
> it.

Write providers against that constraint from the start rather than discovering
it at integration time: `LibrarySource` is deliberately provider-agnostic, and
the reason it is shaped as ranged reads over a path is that a ranged read is
something both a `Blob` and a browser-issued HTTP request can do. Drive was
built that way and needed no exception — `Range` on `files.get?alt=media` is a
ranged read, so a cover comes out of a 400 MB CBZ in Drive the same four small
reads it comes out of a local one.

The credential is where that rule is most easily undone later, and it is the
strongest form of it: the Drive token is deliberately kept somewhere a server
could not reach even if someone wanted it to. `getAccessToken` is not
re-exported from `lib/library/index.ts`, so the provider and its own connect
flow are its only callers, and nothing in the app carries a Google token to
Vanga's own origin. There is no committed test holding that line — `apps/web`
has no test harness — so it is held by the module boundary and by review.

### 5.11 The catalogue, identity, and opening from a shelf

**Why there is a catalogue at all.** Walking a few hundred series costs thousands
of `getFile` calls, which is far too slow to do on every visit. So the walk's
conclusions are written to IndexedDB, database `svr:library`
(`lib/library/db.ts`), and every screen reads that instead of the folder. Four
stores: `sources`, `series`, `chapters`, `covers`. The last three are keyed
`[sourceId, path]`, so one source's rows are a contiguous key range, dropping a
source is three range deletes, and the only query in the app that is not a key
lookup or a whole-source read is "the chapters of this series", which has an
index. A scan's conclusions land in one transaction, so a scan interrupted by a
closed tab or a revoked permission leaves the previous catalogue intact instead
of a library with some series deleted and their replacements not yet written.

**A database of its own, not a store inside `svr:chapters`.** That one holds page
blobs and evicts the oldest chapter to stay under quota (§5.9). A catalogue that
gets evicted is a library that empties itself. Different lifetimes, different
databases — and the two are joined only by a job id.

**A scan reconciles; it does not rebuild.** Two columns cannot be re-derived by
walking a folder: `jobId`, which says these bytes have already been panelled,
and `lastReadAt`. Dropping the catalogue and re-walking would lose both, so
`reconcile` (`lib/library/scan.ts`) compares what is stored against what the walk
found and writes only the differences. It is deliberately pure — every input is
an argument, `scannedAt` included — which is what makes the rule that actually
matters testable without a browser: **when a chapter's bytes change, its `jobId`
no longer describes them and has to go.** A folder with nothing readable in it is
not listed as a series; it is far more often a stray directory than a series the
parser failed on, and listing it would give the user a shelf entry they cannot
open.

One wrinkle worth knowing before changing it: the chapter-name parser (§5.9)
gives up on a number with nothing in front of it, because that is a chapter
naming itself and no series. Inside a library that is the *normal* case — a
folder called `Chapter 2 - The Sea` is only named relative to the series folder
above it — so the scan hands the parser the series name in front of the chapter
name and discards the series it reads back out. The folder already said that.

**What identifies a chapter is `(sourceId, path)`, not its job id.** The
content-hash job id (§4.9) is *discovered*: unknown until the chapter is first
opened, then written back onto the row before the first byte is uploaded, which
is what makes an interrupted upload resumable rather than repeated. Four
consequences follow, and they are all easy to get wrong in the other direction:

* **Two rows may share a job id, legitimately.** The same chapter filed under two
  series, or a duplicate left on disk, hashes to the same job. Nothing dedupes
  them and nothing should: they are two things on the shelf, they are listed
  twice, and they open to the same panelled chapter, which is the correct answer.
* **A changed size or mtime clears the job id**, in `reconcile`. The id names a
  set of page hashes, so different bytes are a different chapter.
* **A stale id that survives that check is corrected by the bytes anyway.** The
  ordinary open path hashes the pages, the server answers with the id those
  hashes make, and the row is overwritten with it. The mtime rule is an
  optimisation over the truth, not the truth — which is why a provider whose
  mtimes are unreliable degrades to a redundant hash rather than to a wrong
  chapter. Drive is that provider: its `modifiedTime` moves when a file's
  metadata is touched as well as its bytes, so a Drive shelf clears job ids that
  were still good and pays a re-hash it did not need. That is the harmless
  direction for it to be wrong in, and it is the reason the rule is stated as
  "different bytes are a different chapter" rather than "the same mtime is the
  same chapter".
* **`lastReadAt` is carried across a rescan**, because where someone got to is
  about the chapter and not about the bytes: it survives a re-encode or a
  re-download.

**Covers are keyed by the file the picture came from, not by the series.** This
is the piece most likely to look arbitrary. Keying by source file makes the cache
self-invalidating: `reconcile` already deletes the cover row of a chapter whose
bytes changed, of a cover file that was replaced, and of anything that left the
shelf, so a shelf edited on disk shows the new picture after the next scan
without the cover code having to notice. Keying by series was rejected because it
would have needed a second invalidation rule, running on a different trigger,
that nothing currently writes — and a thumbnail cache that goes stale silently is
worse than none, because the wrong cover looks like a bug in the scan.

The one case a deletion cannot catch is a cover file overwritten in place: same
path, new bytes. That is what `SeriesRow.mtime` is for, and why a field named
after the series carries the *cover file's* timestamp: the picture beside the
chapters stands in for a folder's own timestamp, and a cached thumbnail is used
only while its `mtime` still matches the origin's. Both providers do this, for
different reasons. A local directory has no modification time through the
File System Access API at all. A Drive folder does have one, and it is worse than
none for this purpose — it moves whenever anything inside is touched, so using it
would re-thumbnail an entire shelf after any edit anywhere in it.

The same reasoning is why a folder chapter's `size` and `mtime` are summed and
maxed over its pages rather than taken from the folder: it keeps the two
providers' rows field-identical, and it keeps the rule above honest, since a page
added, replaced or removed then changes the chapter row and clears the job id on
it.

Which file stands for a series is decided from catalogue rows alone
(`coverOrigin`, pure): the series' own cover file if the shelf has one, else the
first chapter in reading order, else nothing. So the cached case never touches
the folder at all — it is one key lookup. A miss reads the origin, which for an
archive means the central directory and one entry, four small ranged reads
(§5.9) rather than the whole file. The result is scaled to 320 px wide (scaled
only *down*; a small cover blown up would be larger than the file it came from
and no better to look at) and stored as WebP, three at a time, because the decode
is the long pole and more parallel decodes make the whole grid arrive later
rather than the first row arriving sooner.

Covers are also deferred until they are wanted: a tile asks only when it comes
within 500 px of the viewport, and asks once. A cover that fails is remembered
for the rest of the visit so a scroll does not grind against a corrupt archive,
with one exception — a folder that is not connected right now, which is a fact
about the folder rather than the bytes, and remembering it would leave every
tile blank until a reload even after the user reconnects.

**A shelf is read whole.** One pass for the series and one for every chapter of
the source, grouped in memory, rather than an indexed read per tile: every tile
needs its chapter count, whether anything has been read, and which file its cover
comes from, and those rows all live in the same key range anyway. Two tabs are
two catalogues read at two moments, and the second finds out about a rescan when
it rescans or reloads; IndexedDB has no `storage` event to do better with. A
newly connected folder is scanned automatically, once per source per visit — a
library that shows nothing until you find the Rescan button looks broken, and a
scan that fails must not become a loop.

**Opening a chapter from a shelf.** The machine is §5.3's, entered from
`openLibraryChapter`. Three things are different:

*What the chapter is called.* `ComicInfo.xml` still wins field by field, and
below it now sits the shelf rather than the filename: the series folder names the
series, and the row carries the number and title the scan parsed with that name
in front of it. Both are strictly more than the file's own name says. The
filename parse is the last resort it always was, and none of it is load-bearing
— the job is named by page hashes, so a bad parse costs a wrong caption (§5.9).

*The fast path.* A chapter this browser has already read can go straight to the
reader with no unpacking, hashing or uploading. Three conditions, asked in that
order because each costs more than the last: the row remembers a job id, this
browser still holds that job's pages, and `GET /jobs/{id}` says the job is
openable — `ready`, or `detecting` with a published batch, and never `failed`,
whose lingering batch count is exactly the trap the shared `isOpenable` rule
exists to avoid (§5.7). The middle one is the one that actually bites — the chapter store keeps
ten chapters and evicts the oldest (§5.9), so a job id easily outlives the images
it names.

**That check is why a shelf click can never land on the "not on this device"
overlay** (§5.7). Trusting the job id instead would mount the reader on a
manifest whose images were evicted last week, which is the one failure in this
app that looks like data loss and is not. Falling through to a normal open costs
almost nothing by comparison: the pages hash to what the server already
predicted, so `needed_pages` comes back empty or nearly so, nothing is uploaded,
and the store is rewritten on the way past. (The one residual case is the one
§5.3 already accepts for any open: a save refused for quota or private browsing,
which is not worth refusing the chapter over.)

*Progress is read, never written.* The reader writes its position to
localStorage under the manifest URL and is the only writer (§5.7,
`lib/reader-progress.ts`); the shelf reads that key for every row that has a job
id and renders it as a bar, a page count, or a "Continue" chip. The catalogue
deliberately keeps no page position of its own: one record with one writer cannot
disagree with itself, and the alternative would have the library and the reader
racing over the same fact. What the shelf *does* write is `lastReadAt`, on open,
and its only use is ranking which unfinished chapter "Continue" should resume:
`continueTarget` takes the later of it and the reader's own `updated_at`, so a
stored record missing that field still ranks by something. A `storage`
listener keeps the numbers honest across tabs, and within one tab it is what
carries the reader's own writes out of the iframe, which is a separate document.

---

## 6. Required new code in `svr`

### 6.1 Source connectors — retired 2026-08-27

> **Deleted.** `svr/download/mangakatana/` and `svr/download/mangaplus/` are
> gone, and with them `download_chapter(url, out_dir, *, on_progress) ->
> ChapterMeta` — the contract the pipeline's stage 1 called, which raised
> `SourceUnreachableError`, `ChapterNotFoundError` and `DownloadFailedError` so
> the runner could map them one-for-one onto `JobError.code`. The MangaKatana
> package had split into `download.py` and a `browse.py` holding the search and
> book-page scrapers behind the `/search/katana` and
> `/titles/katana/{slug}/chapters` routes (§4.1). Nothing in the repo fetches a
> chapter from a third-party site any more.
>
> **And then the rest of it.** `svr/download/` kept `base.py` (the `SourceError`
> hierarchy) and `fetch.py` (paced concurrent image fetching) for one increment,
> on the reasoning that both were source-agnostic and the replacement stage would
> want them. Neither turned out to be true of assembly: it reads objects out of
> the same bucket in the same region, so there is no remote host to pace, and its
> one distinguishable failure is a page with no answer anywhere, which it defines
> locally as `MissingPagesError` (§4.5). With the error ladder's last caller gone
> the package had no members left, and the directory is deleted.

**Two things learned here are worth keeping.** The first is the typed-exception
discipline: the connector raised named errors rather than `RuntimeError`, so the
runner mapped each to a user-facing `JobError.code` without parsing strings. Any
future ingestion path should do the same, and assembly does — `MissingPagesError`
exists so that "a page has no answer anywhere" reports as `interrupted`, which is
retryable, instead of falling into the `internal` catch-all that would tell a
reader their chapter is broken when it is merely incomplete. The second is the browse-side latency
trick, which was genuinely non-obvious: MangaKatana's search page names no
author, so `/search/katana` returned immediately with empty `author` fields and
the server filled the top results' authors into its cache a few seconds later
from the site's search-suggestion endpoint, leaving clients to refetch the same
query once or twice. That shape — answer now with what you have, backfill the
expensive field, let the client re-ask — is reusable well beyond scraping.

**What retired them** is the pivot (§4.10, §7), not any defect in the code. They
worked, including from DigitalOcean egress; see the production measurements in
`docs/deployment.md`.

### 6.2 Progress callback on download — retired with §6.1

> **Gone with the connectors.** This added a single `on_progress` parameter to
> the download loop, called once per page save with `(i, total)`, and it is what
> drove the "Downloading page 7 of 24…" line in the status card (§5.5). There is
> no download loop left to call it from. The per-page progress the reader still
> sees during `detecting` comes from the detector's own heartbeat, which is a
> separate mechanism and is unaffected (§4.16).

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
| 1 | MangaKatana URL pattern | ~~Reference URL: `https://mangakatana.com/manga/boku-no-hero-academia.551/c1`. Regex in §4.10 updated accordingly.~~ **Moot** since 2026-08-27: there is no URL to match (see the pivot row below, and §4.10). |
| 2 | Monorepo tooling | Makefile only. No Turbo / Bun scripts / Nx. |
| 3 | `.env.example` | Committed at `apps/api/.env.example`. Real `.env` git-ignored. |
| 4 | Reader location | **Moved** from root `web/` to `apps/web/public/reader/`. `svr-reader serve` CLI updated accordingly (§6.3). |
| 5 | Model warm-up | ~~Loaded in FastAPI `lifespan`~~ — **moved**. The worker warms it at its own startup (`SVR_WARM_MODEL`); the API loads no model at all. |
| 6 | CORS | Same-origin deployment. CORS config exists only for the Vite dev server (§4.13). Still true: in production `web` and `api` sit behind one hostname. |
| 7 | Job GC | **Still not implemented, now a deliberate decision.** Measured: ~10 MB/chapter against 250 GiB included storage (~27k chapters), and one worker is too slow to fill it. When added, it must call `registry.evict()` as well as deleting objects, or the API keeps serving `ready` for chapters that no longer exist. |
| — | Auto-retry on failed | **Never for a verdict** — a chapter that could not be fetched or panelled stays failed, with the full error in `error.log`. **Amended** for failures where nothing was ever decided: `abandoned` and `interrupted` are in `RETRYABLE_ERROR_CODES`, and re-submitting resumes (or rebuilds) rather than replaying the cached failure. See §4.9 / §4.16 / §4.17. |
| — | Whose CPU is it | **The reader's, while they are there.** Presence is a held-open SSE connection plus the requests a live client already makes, page uploads included since ingestion moved to the browser. A job nobody is waiting for is skipped at claim, preempted mid-run, or dropped mid-upload (§4.16). Erring high on the threshold is deliberate: too high wastes a batch of one worker slot, too low takes a chapter from someone who never left. |
| — | Unit of scheduling | **The first detection batch, not the chapter.** A chapter opens on batch one and fills in underneath the reader, so a fresh submission outranks the remaining batches of one already being read. Two lanes, and a hand-off only when fresh work is actually waiting to justify the scratch rebuild it costs (§4.17). |
| — | Model isolation | ~~In-thread via `asyncio.to_thread`~~ — **done**. The detector runs in `apps/worker`, a separately deployable component; the API never imports torch. |
| — | Where the pages come from (**2026-08-27**) | **The user brings them.** Vanga no longer fetches chapters from third-party sites. The aggregator-reader design was coherent while Vanga was a personal tool run on one machine for one reader, and the connectors worked. What retired it is the move to hosting it publicly: a service that reproduces third-party content on a user's instruction is, per *VCAST v RTI*, making that reproduction itself, and so forfeits both the user's private-copying exception and the hosting safe harbours. That is a property of *who fetches*, which no allowlist or rate limit changes. Excised in one pass: both connectors (§6.1), the five browse/catalog routes and their models (§4.1, §4.2), the Spaces catalog prefix, all search UI, and URL validation and URL-derived job identity (§4.10, §4.9). `POST /chapters` answered `503` for one increment; **since then it is a negotiation** — page hashes in, `needed_pages` out, the client `PUT`ing the bytes the server does not already have an answer for (§4.1). The worker's half landed next: assembly reads those uploads and the cross-user prediction cache instead of fetching anything (§4.5), and `svr/download/` is gone entirely (§6.1). The browser's half closed it: a CBZ or folder is unpacked, hashed and named client-side, the needed pages are uploaded, and the reader is handed the images out of the browser's own store (§5.3, §5.9, §5.7). **The pivot is complete end to end** — this row had one open item for two increments and now has none. |
| — | Where a page's *bytes* live (**2026-08-27**) | **With the client, and transiently in `uploads/`.** The server keeps no copy of a page image past the job that needed it: `uploads/{id}/` is deleted on `ready` and on a verdict, and nothing re-publishes the bytes under `jobs/{id}/pages/` (§4.8). Predictions are the opposite and are shared across users forever, because coordinates are geometry *about* a page rather than a copy of it (§4.9). This splits what the pre-pivot design treated as one artifact, and the split is the whole reason a cross-user cache is defensible at all. **"With the client" now has an address:** IndexedDB, ten chapters, least-recently-opened evicted (§5.9). For a page the cache already answered, the server never receives the bytes at all, so that copy is the only one in existence — which makes a chapter's readability a property of the device it was opened on, and makes a shared `/read/:jobId` link a link to geometry without pictures (§5.7). |
| — | Where a library lives (**2026-08-28**) | **Entirely in the browser, and it must stay there.** Connecting a folder gives the browser a shelf; it gives the server nothing. The catalogue, the covers and the read state are in IndexedDB and localStorage, and a remote provider's credential is in tab memory and nowhere at all; a submission carries the same chapter labels any other open carries and nothing about the shelf around it, and no API route takes a source id or a path (§5.10, §5.11). This is the pivot row above applied one level further out: the reason the server may not hold the shape of a library is the same reason it may not fetch a chapter. The consequence to plan around is that the **cloud-CORS proxy is forbidden** — when a remote provider cannot be reached from the browser, the answer is that Vanga does not support that source, not that the API fetches it (§5.10). **Held under the first cloud provider (2026-08-28):** Google Drive shipped needing no exception, because `googleapis.com` serves CORS and `Range` on `files.get` is the same ranged read a `Blob` answers. Where the rule now bites is the credential rather than the bytes: the Drive access token lives in one module's memory, is never persisted, and never leaves the tab. |
| — | What identifies a chapter on a shelf (**2026-08-28**) | **`(sourceId, path)`. The job id is discovered, not identity.** A catalogue row remembers which job its bytes were panelled under, cleared when size or mtime change and overwritten by the hashes on the next open, so the id is an optimisation over the truth rather than the truth. Two rows may share one job id and are still two chapters. The alternative — keying the shelf by content hash — would have had to hash every file on every scan, which is the cost the catalogue exists to avoid, and would have merged duplicates the user can see in their own folders (§5.11). |
| — | How much of a Drive to ask for (**2026-08-30**, amending 2026-08-28) | **`drive.file` and Google's Picker: one pick is one library, and no verification review.** `drive.file` is non-sensitive and grants access to nothing but what the user picked, so a user hands over one folder rather than their whole Drive and Vanga can launch publicly with no review from Google. **What this reversed, and why it was right at the time:** on 2026-08-28 the recorded answer was `drive.readonly` plus a pasted folder link, chosen because it is the only combination that can list a folder whose id was merely *typed* at it, and listing a folder recursively is the whole feature — the Picker path was left a deliberate stub because building it before knowing whether its grant recurses would have been building what the experiment might rule out. That reasoning still holds for any acquisition path without a Picker, which is why `parseDriveFolderLink` and the paste form are kept: the two constants (`GDRIVE_SCOPE`, `FOLDER_ACQUISITION`) stayed constants rather than branches so the flip would be small, and they are still the way back. **What retired it** is the measurement, done 2026-08-30: under `drive.file`, picking a folder through a Picker carrying `setAppId` granted access to the picked folder's children, to a *subfolder's* children, and to a ranged `alt=media` read of a file two levels down (`206`). A library is Series/Chapter, two levels, so one pick covers it. The cost of *not* flipping would have been a CASA security assessment for a restricted scope, or Drive staying a testing-mode feature for listed accounts (§5.10, `docs/deployment.md`). |
| — | Resume: one path or two (**2026-08-27**) | **One.** A continuation runs the same assembly a fresh job runs; `_restore_scratch` is deleted. Two paths were correct while a continuation's inputs (`jobs/{id}/pages/`, `jobs/{id}/preds/`) lived somewhere a fresh job never looked. Mirroring every prediction into the cache as its batch completes removed that difference, and a single path cannot drift from itself (§4.5, §4.17). Pre-pivot chapters keep a narrow second path, `_restore_legacy_chapter`, because the cache is keyed by content hash and nothing ever hashed their pages. |

---

## 8. Delivery order (once approved)

> **Historical.** This sequence was proposed before implementation and was
> followed; it is kept as the record of how the thing was built, not as a plan.
> Step 1 built a connector that has since been deleted (§6.1), and step 8's
> `UrlForm` is gone: submission is now a negotiation plus a page upload, and the
> URL it posted no longer exists as a concept (§4.1, §4.9). The ingestion-shaped
> steps have no successor listed here, deliberately — the replacement flow is
> described in §4.1 and §4.9 rather than re-planned here.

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
