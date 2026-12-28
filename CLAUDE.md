# smart-vanga-reader

Smart online reader for comics **the user supplies**: parse pages into panels + text
regions, render intelligently. Five parts: the `svr` Python library (`src/svr`), a
FastAPI service (`apps/api`, package `svr_api`), an ML worker (`apps/worker`, package
`svr_worker`), a local-only labelling tool (`apps/labeler`, package `svr_labeler`,
never deployed), and a React webapp (`apps/web`) that opens the user's CBZ or folder
in the browser and embeds a vanilla-JS reader (`apps/web/public/reader/`, no build
step — also served standalone by `svr-reader serve`). The webapp is also a **library
over folders the user connects**: one file at a time for a visitor, a browsable shelf
for someone who already keeps a comics folder (`apps/web/src/lib/library/`, §5.10 and
§5.11 of the design doc).

## Commands

```bash
make setup                                      # fresh clone: .venv, CPU torch, all apps, both .env files
make dev                                        # api (:8000) + worker + web (:5173)
.venv/bin/python -m pytest tests -q             # svr suite (~95 tests, torch-free, fast)
.venv/bin/python -m pytest apps/api/tests -q    # API suite (~237 tests, torch-free)
.venv/bin/python -m pytest apps/worker/tests -q # worker suite (~93 tests)
.venv/bin/python -m pytest apps/labeler/tests -q # labeler suite (no network, no GPU)
make labeler                                    # label pages with Claude + SAM (:8100)
make codegen                                    # OpenAPI dump → apps/web TS types
cd apps/web && npm run build                    # tsc -b + vite build (the FE's only gate)
make lint                                       # ruff over every Python file in the repo

make deploy-api | deploy-web | deploy-worker    # build+push+roll out one component
make deploy                                     # all three, one rollout
make deploy-status                              # what's actually running
```

- The four pytest suites can NEVER run in one invocation — each app has a
  `tests/__init__.py`, so they collide as same-named packages during collection. Always
  run them separately (`make test` does this for you).
- Always lint the whole repo (`make lint`), not just the files you touched. Ruff is
  configured in pyproject.toml; it covers Python only and is not in CI.
- Frontend package manager is **npm** (`package-lock.json` is committed).

## Architecture invariants

**0. Nothing in this repo fetches third-party content. The browser sends the pages.**
As of 2026-08-27 the MangaKatana and MangaPlus connectors, the browse/catalog routes
and the search UI are deleted. Ingestion is a negotiation followed by an upload:
`POST /chapters` takes the ordered page hashes plus chapter labels and answers
`ChapterSubmitResponse{status, needed_pages}`, then the client `PUT`s each needed
page's bytes to `/chapters/{job_id}/pages/{page_hash}` (§4.1, §4.9). This is not a
temporary shape to be worked around: a service that reproduces content on a user's
instruction is making that reproduction itself and forfeits the hosting safe
harbours, which is why the pivot happened. **Do not re-add server-side fetching of a
user-named URL** — not as a convenience, not behind a flag, not "just for dev".
Both halves are built: `apps/web` opens a CBZ or a folder of images entirely in the
browser (unpack, hash, measure, upload), and renders the chapter from its own copy.
Ten things follow that are easy to misread:
   - **The page hash is the whole protocol.** Job identity is content-based
     (`chapter_id_for` over the ordered page hashes, `jobs/ids.py`), the cross-user
     prediction cache is keyed by page hash, and an upload's body is re-hashed
     server-side before it is stored (`400 hash_mismatch`). That last check is the
     cache-poisoning defence, not a formality: bytes stored under a hash they do not
     have would hand somebody else's chapter an answer computed from this one.
   - **`downloading` means "receiving pages from the browser".** The state kept its
     name through the pivot; the direction reversed. It is therefore *not* in
     `CLAIMED_STATES` (only `detecting` is) — no worker owns a job in it, so
     `reap_stale` must not touch it, and `registry.abandon_idle_uploads` fails it as
     `abandoned` instead when the submitter goes quiet.
   - **The pipeline's first stage assembles, it does not fetch.** `_fetch_pages`
     reads `jobs/{id}/pages.json` and puts one answer per page into scratch: the
     cross-user prediction cache first, `uploads/{id}/` second, and
     `MissingPagesError` → `failed(interrupted)` if neither has it (retryable, so
     the uploads are kept and the re-submission asks only for what is gone). A page
     answered from the cache is never pulled and never detected. Fresh jobs and
     continuations run this same stage — `_restore_scratch` is gone — and resume
     works because every new prediction is mirrored into the cache as its batch
     completes, so re-assembling a half-detected chapter finds its earlier batches
     sitting there. The worker therefore **never reports `downloading`**: assembly
     is a message over `queued`, then straight to `detecting`.
   - **Page names in one submission must be unique by stem.** A page's name is its
     filename in scratch, the stem its prediction is stored under, and the key the
     manifest looks that prediction up by, so `001.jpg` alongside `001.png` is a
     page that stays pending for the life of the chapter. `_page_specs` rejects the
     job as `internal` naming both offenders, and also rejects anything that is not
     a plain basename. This is a contract the client has to meet, not something the
     worker can repair. `apps/web` meets it by *generating* names — zero-padded
     reading-order index plus extension, `0001.jpg` — rather than passing archive
     paths through. Don't "fix" that back to the original filenames; the check
     stays as the contract for any other client (`lib/chapter-source.ts`, §5.3).
   - **Nothing writes `jobs/{id}/pages/` any more, and the browser holds the only
     copy.** A job created after the pivot publishes no page images at all;
     `GET /chapters/{id}/pages/{file}` and the `_restore_legacy_chapter` path exist
     for pre-pivot jobs still in the bucket. `apps/web` keeps the pages it opened in
     IndexedDB (`svr:chapters`, 10 chapters LRU) and hands them to the reader as
     blob URLs over `postMessage`; for a page the prediction cache already answered,
     the server never receives the bytes at all, so that copy is the only one in
     existence. A chapter whose pages are not on this device is a normal outcome
     (shared link, other browser, evicted) and the reader says so through the
     `missing` reader event. See §5.9 and §5.7. The library's fast path is guarded
     on exactly this: a shelf click skips straight to the reader only after
     `hasChapterPages(jobId)` says the store still holds them, because a remembered
     job id easily outlives the images it names. Don't drop that check to save a
     lookup — it is what keeps a click on your own shelf off the "not on this
     device" overlay (§5.11).
   - **The reader must keep working without an app behind it.** `pageSrc()` in
     `reader.js` prefers the handed-over local pages and falls back to
     `${pages_base}/${page.image}`; that fallback is the live path for
     `svr-reader serve` and the bundled `/tutorial` demo, not dead code. The
     `local=1` query flag is what tells the reader to wait for the message before
     its first render, and `read.tsx` sets it only when it actually holds pages.
   - **A webtoon's pages are not the images that were opened.** `apps/web` recognises
     one, joins its images and cuts them again at blank gaps (`lib/webtoon.ts`,
     `lib/webtoon-cut.ts`), and those pieces are what is hashed, uploaded, stored and
     read. The reader shows them as one scroll (`scroll=1`, `reader/scroll.js`). That
     flag lives in the browser's chapter store only; don't add it to the API (§5.7,
     §5.9).
   - **`needed_pages` is a cache answer, not a diff of what you sent.** A page is
     unneeded if its prediction is already in `preds/{detector}/{revision}/` or its
     bytes are already uploaded against this job, so an empty list queues the job
     immediately and a reopened tab can finish an interrupted upload.
   - **The library is client-side, and the CORS proxy is the trap.** A connected
     folder's catalogue, covers and read state live in the browser (`svr:library`
     in IndexedDB), a remote provider's credential lives in tab memory only (next
     bullet), and **no API route takes a source id or a path** — a shelf open
     sends the same `ChapterMeta` labels any open sends and nothing about the
     shelf around the chapter, so there is nothing on the server to point at a
     library with. The first CORS failure on a cloud provider will suggest an API
     route that fetches a user-named file id server-side. That is the same fact
     pattern as fetching a user-named URL and it must not be built: a provider
     fetches from the browser with the user's own credentials, or Vanga does not
     support that source (§5.10, and the library row in §7).
   - **The Drive token never leaves the tab.** `lib/library/gdrive-auth.ts` holds
     the Google access token in a module variable and nothing else — not
     localStorage, not IndexedDB, not the source record, and never a request to
     Vanga's own origin. `getAccessToken` is deliberately not re-exported from
     `lib/library/index.ts`, so the Drive provider is its only caller; keep it
     that way. Every Drive request goes browser→`googleapis.com`. The scope is
     `drive.file` and a folder is chosen through Google's Picker
     (`pickDriveFolder`), settled by measurement on **2026-08-30**: picking a
     folder does extend the grant to its subfolders, verified two levels down,
     which is the depth a Series/Chapter library needs, so one pick is one
     library. That is what lets Vanga ship Drive publicly with **no Google
     verification review** — `drive.file` is non-sensitive where `drive.readonly`
     is restricted. `GDRIVE_SCOPE` and `FOLDER_ACQUISITION` stay constants
     because they are the flip back to the recorded fallback (`drive.readonly`
     plus a pasted link, which is the only thing that can list a folder id merely
     typed at it); `parseDriveFolderLink` and the paste form are dead-but-kept
     for that reason, so don't delete them as unused. Three public build-time
     constants, like the PostHog key: `GDRIVE_CLIENT_ID`, `GDRIVE_API_KEY` (the
     Picker developer key) and `GDRIVE_APP_ID` (the Cloud project number, without
     which a Picker opens, picks and grants nothing). `apps/web` has no env
     plumbing and does not need any (§5.10, the scope row in §7,
     `docs/deployment.md`).

   See §4.1, §4.5, §4.8, §4.9, §4.10, §5.3, §5.7, §5.9, §5.10, §5.11 and the pivot
   rows in §7 of `docs/webapp-architecture.md`.

1. **`svr.core` is torch-free** (schema, order, geometry, paths). CI installs with no
   extras and imports it. Device/dtype helpers live in `svr.detect.device` for this reason.
2. **The API process never imports torch.** Inference lives in `apps/worker`; `apps/api`
   installs `smart-vanga-reader` with no extras. Elsewhere heavy imports
   (torch/transformers/peft) stay lazy — inside function bodies or CLI subcommand branches
   (see `svr/detect/cli.py`, `svr_worker/models.py`).
2b. **API↔worker handoff:** workers have no HTTP ingress, so they long-poll
   `GET /internal/jobs/next` and push progress to `POST /internal/jobs/{id}/status`, both
   behind `SVR_INTERNAL_TOKEN`. The API applies those pushes through the same
   `registry.update` as before, so SSE fan-out is unchanged. `/internal/*` is
   `include_in_schema=False` and must stay out of `api.generated.ts`. The queue is
   in-memory (`svr_api/jobs/queue.py`), which pins the API to **one instance** until a
   `ValkeyQueue` replaces it.
2c. **The status response is the only channel to a running job** — nothing can push to a
   worker. It answers with a `WorkerDirective` (`status` + `action`), and the pipeline
   obeys it at two stage boundaries only, at the *start* of assembly and after each
   detection batch (`raise_for_directive`). Assembly checks on the way in rather than
   on the way out because it now costs seconds rather than minutes: there is no point
   assembling a chapter to find out afterwards that nobody wants it. That check used
   to sit after the download, when the stage was the expensive one.
   Per-page heartbeats deliberately ignore it: they fire
   from a detector thread, and raising there lands inside model code. Two actions matter —
   `stop` when nobody is waiting for the chapter (§4.16 of the design doc) and `hand_off`
   when a fresh submission outranks it (§4.17). Presence is tracked in memory by
   `registry.touch`/`is_abandoned`, never on `JobStatus`; a live SSE subscriber counts as
   present on its own, which is why **both** the status card and the reader hold a stream.
2d. **The queue has two lanes.** Fresh submissions outrank continuations, because what a
   reader waits for is the *first* detection batch. A continuation carries
   `QueuedJob.resume=True` and no cursor — it re-runs the same assembly a fresh job
   does and counts the leading batches whose predictions came back with the pages
   (`_completed_batches`). What makes that work is the prediction cache: each batch's
   output is written there as the batch completes, so storage is the durable record and
   a dropped or restart-orphaned chapter resumes instead of rebuilding. `resume` changes
   nothing but the message shown while scratch is rebuilt, which is why running a
   continuation twice is harmless.
   Anything reading `queue.depth()` for abuse protection wants `fresh_depth()` instead.
3. Detectors implement the `Predictor` Protocol (`src/svr/detect/base.py`); prediction
   serialization goes only through `svr/detect/io.py`; the training-time eval hook
   (`svr/eval/detection_eval.py`) never imports a detector.
4. **Deployment target is CPU.** `magi_v2` is the worker default, `magi_v2_ultra` the
   richer CPU-fast option, `magi_v3` offline-only (autoregressive decode too slow for
   reads). Fine-tuned checkpoints live in `models/` (git-ignored), so a deployed worker
   sets `SVR_MODEL_SOURCE=spaces` and fetches `models/{detector}/{revision}/` on boot —
   **prefix-free**, since a checkpoint is immutable and one copy serves dev and prod.
   Publish one with `scripts/upload_model.py`.
5. **`svr.core.order` and `svr.eval.*` move CI metrics.** `.github/workflows/eval.yml`
   enforces regression floors against committed prediction sets in `data/predictions/`.
   If you touch these modules (or those committed predictions), run `svr-eval` locally and
   report metric deltas.
6. **Wire-contract chain:** `svr_api/schemas.py` → `make codegen` →
   `apps/web/src/types/api.generated.ts` (never hand-edit) → hand-written re-exports in
   `apps/web/src/types/api.ts` (needs manual update when schemas are added). Config changes
   touch `svr_api/config.py` + `apps/api/.env.example` (and `svr_worker/config.py` +
   `apps/worker/.env.example` for worker knobs) + usually codegen. Storage settings are
   shared via `svr_api.config.StorageSettings`, which the worker inherits — including
   `SVR_DETECTOR`/`SVR_MODEL_REVISION`, shared because they name the prediction-cache
   namespace both processes must agree on (§4.13); the knobs for *loading* the model
   stay worker-only. The namespace is always the *configured* pair, never
   `ModelInfo.revision` — that reports the checkpoint actually loaded and is
   `"unknown"` for a stock `magi_v2`, so filing predictions under it would put them
   somewhere the API never probes and the cache would silently never hit.
   `apps/api/openapi.json` is gitignored — always regenerate.
7. No `Path(__file__).parents[N]` chains — use `svr.core.paths` or an `SVR_` env var.
8. The design doc is `docs/webapp-architecture.md`; API code cites its § numbers inline.
   Deployment lives in `docs/deployment.md` + `.do/app.yaml`. **`.do/app.yaml` is
   create-time only** — applying it to the running app overwrites the three secrets with
   its `REPLACE_ME` placeholders. Deploys go through `scripts/deploy.sh`, which patches
   image tags into the *live* spec; pushing to DOCR alone deploys nothing.
9. **The API runs at `instance_count: 1`.** The job queue is in-process memory, so a
   second instance owns a second queue. Don't scale it without replacing `InMemoryQueue`.
10. **Container images must set `SVR_REPO_ROOT`.** `svr.core.paths` infers the repo root
   from the package location, which lands on the Python prefix once installed into
   site-packages — a relative `SVR_DATA_DIR=data` then resolves outside the app.
11. **`apps/labeler` is a local tool and stays out of the product.** It sends a page the
   user picked to Claude and stores the boxes as training labels. SAM 2.1 adds balloon
   outlines under a separate `polygon` key, which the box trainers ignore. Tails come only
   from a second request per panel (`svr_labeler/tails.py`); those in the whole-page
   answer are dropped because most were wrong. Nothing else imports it, it has no image
   and no deploy target, and it listens on loopback only because whoever reaches it can
   use up the plan's limits. It runs `claude -p` on the owner's subscription, with every
   `ANTHROPIC_*` variable removed from the child process because a key there would switch
   it to API billing, and never `--bare`, which ignores the subscription login. When the
   plan's limit is reached it stops; it must not fall back to the API. (It first used its
   own API key so that a login on the machine was never used unasked. The owner then asked
   for the plan, on 2026-12-23, to stop paying per page.) Its prompt follows the
   conventions of the hand labels in `data/labels/`, so changing one means checking the
   other. Review mode writes corrected labels to `<labels dir>-reviewed` in the native
   format and scoring prefers a finished page from there; it never writes to the
   originals, which CI scores against. Pages of the chapter without hand labels are for
   training: theirs go to `<labels dir>-train` and are never scored, and the hand-labelled
   pages stay out of training because they are the test set. `svr-labeler corpus <source>
   --out <new>` labels a whole training corpus unattended: it reads the source for its
   page list only, pauses at 80% of a plan limit until the reset, and resumes when run
   again. With `--tails-only` it keeps the source's own panels, asks only for tails and
   writes them as an overlay for `--tail-overlay-root`; that is how Manga109-s gets Claude
   tails without its human labels being touched. `svr-labeler export` adds the chapter's
   training pages to a fully labelled corpus. Those already contain tails, so train on them
   without `--extra-tail-overlay-root`.
   Manga109-s has no tails of its own: pass `--unlabelled-class tail`, or its pages teach
   the model that there are none. Pass it together with a tail overlay that covers only some
   pages: those teach tails, including the ones where none were found, and the rest are
   left out of the tail loss.

## Style rules

- Don't add features, refactor, or introduce abstractions beyond what the task requires.
  No "optional for older callers" kwargs, no back-compat shims, no try/except around
  in-repo imports — design for the callers that exist.
- No cross-module private imports (`from svr.foo import _bar` outside svr.foo). Promote to
  a public name or extract a shared module (`svr.core.*` if torch-free, else `svr.detect.*`).
- Conventional commits: `feat(detect):`, `fix(api):`, `feat(web):`, `refactor(finetune):`.
- New public surface needs tests before PR. Frontend has no test/lint infra — verify in
  the browser or state plainly that you didn't.
- **Docs move with the behaviour, in the same change, unasked.** Stale docs are worse
  than missing ones: a gap makes someone read the code, a wrong paragraph makes them act
  on it. When behaviour changes, check all four surfaces — `CLAUDE.md` (invariants),
  `docs/webapp-architecture.md` (the §-numbered design API code cites inline),
  `docs/deployment.md` (ops), `apps/*/.env.example` (knobs and why their defaults are
  what they are). Correct the stale paragraph rather than appending a newer one beside
  it, and say in the commit what it had been claiming. When a decision is reversed,
  record the old reasoning and what retired it — it was usually right at the time and
  often still holds for a narrower case. Changing a default means grepping for the *old
  value* everywhere, not just editing `config.py`. Dispatch `scribe` to do this in
  parallel with the implementation.

## Agent team (`.claude/agents/`)

- `architect` — read-only design reasoning before non-trivial work; returns a
  recommendation + implementation sketch.
- `be-expert` / `fe-expert` — implementation workers for Python (svr + api) and apps/web.
- `tester` — writes/audits tests; diagnoses failures and routes production fixes back.
- `cleanup-check` — read-only branch hygiene audit before PR; findings carry
  `[BE]`/`[FE]`/`[TEST]` owner tags for dispatch to the workers.
- `scribe` — keeps the written record true to the code. Writes docs, `CLAUDE.md` and
  `.env.example` only, never source, so it runs safely **in parallel** with the
  implementation workers. Dispatch it whenever behaviour changes rather than saving
  docs for a cleanup pass.

## Never

- Run training jobs, large downloads, or touch in-flight training branches as verification.
- Run the pytest suites together, hand-edit `api.generated.ts`, or add a second
  lockfile/package manager to apps/web.
- Install torch in the worker image without the CPU index — the default PyPI wheel
  bundles CUDA and triples the image for a deployment that has no GPU.
- Import torch (or anything that pulls it) from `svr_api` — that would undo the split.
