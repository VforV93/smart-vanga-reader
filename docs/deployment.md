# Deployment — DigitalOcean App Platform

Three independently deployable components sharing one Spaces bucket:

```
        Browser
           │ HTTPS
     ┌─────▼──────────────────────────────────┐
     │ App Platform                           │
     │                                        │
     │  web (nginx)       /                   │
     │  api (service)     /chapters /jobs      │
     │                    /healthz            │
     │       ▲                                │
     │       │ long-poll /internal/jobs/next  │
     │       │ push     /internal/jobs/{id}/… │
     │  ml-worker (worker, no ingress)        │
     └───────┬────────────────────────────────┘
             │
     ┌───────▼────────────────────────────────┐
     │ Spaces  smart-vanga-reader (ams3)      │
     │   prod/jobs/{id}/…   artifacts         │
     │   dev/jobs/{id}/…    local development │
     │   models/{detector}/{revision}/…       │
     └────────────────────────────────────────┘
```

**Why the worker polls the API** rather than the reverse: App Platform
Worker components have no HTTP ingress. Inverting the direction also let
the job registry — and therefore the whole SSE fan-out — stay exactly as
it was when the pipeline ran in-process.

## One-time setup

### 1. Spaces

Bucket `smart-vanga-reader` in `ams3`, **private**. Page images are
served through short-lived presigned URLs, so nothing needs public read.

Generate a **Spaces key** (API → Spaces Keys — *not* a Personal Access
Token; a PAT cannot read bucket objects), scoped to this bucket with
read + write + delete.

### 2. Publish the model checkpoint

`models/` is git-ignored, so the image ships without weights:

```bash
python scripts/upload_model.py \
  --name magi_v2_ultra --revision step-12000 \
  --source-dir models/finetune/magi-v2-ultra-merged-v2/step-12000
```

Objects land at `models/{name}/{revision}/` with **no environment
prefix** — a checkpoint is immutable and identified by its revision, so
one copy serves dev and prod.

### 3. Internal token

```bash
openssl rand -hex 32
```

The same value goes on **both** the api and ml-worker components. Without
it the API refuses to boot: an unauthenticated `/internal/*` would let
anyone drain the queue or forge job progress.

### 4. Build and push the images

```bash
make images-push          # all three, linux/amd64, tagged main-<sha>
```

App Platform runs amd64; a build on Apple silicon without `--platform`
produces arm64 images that fail to start. Emulation is cheap here
because nothing compiles from source (api 35 s, worker 83 s).

### 5. Create the app

```bash
doctl apps spec validate .do/app.yaml     # exits 0 if the spec is sound
doctl apps create --spec .do/app.yaml
```

**No GitHub connection is required.** All three components pull from
DOCR. That is why the frontend is an nginx service rather than an App
Platform static site: static sites can only build from git (`image:` is
rejected with `unknown field "image"`), which would have meant
authorizing DigitalOcean's GitHub App on the repo. The trade is a $5
service instead of free static hosting.

Then set the three secrets (`SVR_SPACES_KEY`, `SVR_SPACES_SECRET`,
`SVR_INTERNAL_TOKEN`) in the console — the committed spec carries
`REPLACE_ME` placeholders, and a deploy with those unset fails at boot
by design.

## Sizing

Measured on a real 22-page chapter, not estimated:

| Component | Peak memory | Slug | $/mo |
|---|---|---|---|
| web | nginx, single-digit MiB | `basic-xxs` (512 MiB) | 5 |
| api | 80 MiB | `basic-xxs` (512 MiB) | 5 |
| ml-worker | 801 MiB | `basic-s` (2 GiB) | 20 |
| Spaces | — | — | ~5 |
| Registry | 628 MB compressed | Basic | 5 |

`basic-xs` (1 GiB, $10) would run the worker at ~80% utilisation with no
headroom for a longer chapter. 2 GiB is the honest choice.

Throughput on one shared vCPU: **~1.3 s/page** for detection (vs 0.4 s
on Apple-silicon MPS). A 52-page chapter is roughly 40 s download +
70 s detect.

Routing: `web` owns `/` as a catch-all and `api` owns the longer
prefixes (`/chapters`, `/jobs`, `/healthz`), which win on longest-prefix
match. `/internal/*` therefore lands on nginx's SPA fallback and the
API's worker endpoints stay unreachable from the internet — the worker
reaches them over the app's internal network.

**The API must stay at `instance_count: 1`.** The job queue lives in
that process's memory, so a second instance owns a second queue and
workers claim from whichever they happen to reach. Replacing
`InMemoryQueue` with a Valkey-backed one is what lifts this.

## Local rehearsal

`docker compose up --build` runs the same two images against the real
bucket under the `dev/` prefix. This covers everything except App
Platform's router.

## Abuse protection

Submissions are limited to `SVR_SUBMIT_LIMIT` per client per
`SVR_SUBMIT_WINDOW_SECONDS` (10/hour), the queue is capped at
`SVR_MAX_QUEUE_DEPTH` (503 past it), and bodies over
`SVR_MAX_REQUEST_BYTES` are refused with 413 before being buffered.

**Retention is deliberately absent.** A chapter averages 10 MB and the
$5 Spaces plan includes 250 GiB — about 27,000 chapters — while a single
worker at ~7 min/chapter would need months of continuous saturation to
fill it. Storage is not the pressure point; the in-memory queue is.

**`SVR_TRUSTED_PROXY_HOPS` is load-bearing and fails open.** The client
IP is read that many entries from the right of `X-Forwarded-For`. On App
Platform the chain arrives as `client, cloudflare-edge` — Cloudflare
appends the real client IP, the platform ingress appends Cloudflare's —
so the correct value is **2**. Set it wrong and every request keys on a
per-request edge address, giving each its own bucket and silently
disabling the limit. The `chapters.submit` log line prints both the raw
chain and the resolved client, so this is checkable rather than assumed:

```
chapters.submit client=79.34.13.174 xff='79.34.13.174,172.69.68.176' …
```

Verify after any platform change with 11 rapid submissions — the 11th
should be 429.

## Known gaps
- **No retention sweep.** Not needed at current capacity (see above), but
  `prod/` does grow monotonically. When it is added, it must call
  `registry.evict()` as well as deleting objects, or the API keeps
  serving `ready` for chapters that no longer exist.
- **Cold start re-downloads the checkpoint.** App Platform disks are
  ephemeral, so every restart pulls ~174 MB from Spaces. Same region,
  so seconds — but it is on the critical path before the first job.
- **URL ingestion only.** Upload support (Phase 3) is not built. Source
  reachability from a datacenter IP was verified from an Azure runner;
  DigitalOcean's egress is a different ASN and is only truly proven by
  this deployment.

## Measured in production

First deploy, 52-page chapter, `basic-s` worker:

| Phase | Time |
|---|---|
| Weight download from Spaces (same region) | 5 s |
| Model warm-up | 15 s |
| Chapter download (52 pages) | 33 s |
| Detection (52 pages) | 373 s — **~7.2 s/page** |

Detection is **5× slower than a local container** (~1.3 s/page), because
`basic-s` is one *shared* vCPU. A 52-page chapter is ~7 minutes end to
end. If that is too slow, the lever is a dedicated-CPU instance
(`apps-d-1vcpu-2gb`, $39/mo) — not `SVR_MODEL_THREADS`, which cannot
create CPU that isn't there.

Two things this deploy settled:

- **SSE is not buffered** by App Platform's router. Frames arrived
  incrementally across the full 406 s job, so `use-job-events.ts` needs
  no polling fallback.
- **Scraping works from DigitalOcean egress.** The Azure-runner probe
  was only a proxy for this; the real thing downloads 52 pages in 33 s.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| API exits at boot | `SVR_INTERNAL_TOKEN` unset |
| API exits with `StorageError` | `SVR_SPACES_KEY`/`SECRET` unset |
| `worker.claim.unreachable` in logs | `${api.PRIVATE_URL}` did not resolve |
| Worker 401s on every claim | token differs between the two components |
| `WeightsNotFoundError` at boot | checkpoint not published, or `SVR_MODEL_REVISION` mismatch |
| Jobs stay `queued` forever | no worker running, or it cannot reach the API |
| Manifest 500s on a `ready` job | artifacts deleted under a running API (see retention gap) |
| Every route 404s | missing `preserve_path_prefix: true` — App Platform strips the matched prefix, so /healthz arrives as / |
