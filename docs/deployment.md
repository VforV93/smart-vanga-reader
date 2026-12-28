# Deployment — DigitalOcean App Platform

Three independently deployable components sharing one Spaces bucket:

```
        Browser ─────────►  accounts.google.com   (sign-in)
           │                www.googleapis.com    (Drive listings + bytes)
           │ HTTPS          the user's own token, held in the tab,
           │                never sent to anything below (note §5.10)
     ┌─────▼──────────────────────────────────┐
     │ App Platform                           │
     │                                        │
     │  web (nginx)       /                   │
     │  api (service)     /chapters /jobs     │
     │                    /healthz            │
     │       ▲                                │
     │       │ long-poll /internal/jobs/next  │
     │       │ push     /internal/jobs/{id}/… │
     │  ml-worker (worker, no ingress)        │
     └───────┬────────────────────────────────┘
             │
     ┌───────▼────────────────────────────────┐
     │ Spaces  smart-vanga-reader (ams3)      │
     │   prod/jobs/{id}/…      artifacts      │
     │   prod/uploads/{id}/…   page bytes     │
     │   prod/preds/{det}/{rev}/…  pred cache │
     │   dev/…                 local dev      │
     │   models/{detector}/{revision}/…       │
     └────────────────────────────────────────┘
```

**Why the worker polls the API** rather than the reverse: App Platform
Worker components have no HTTP ingress. Inverting the direction also let
the job registry — and therefore the whole SSE fan-out — stay exactly as
it was when the pipeline ran in-process.

## One-time setup

### 1. Spaces

Bucket `smart-vanga-reader` in `ams3`, **private**. Nothing in it needs
public read: the one route that hands the browser bytes from the bucket,
`GET /chapters/{id}/pages/{file}`, redirects to a short-lived presigned
URL (`SVR_PRESIGNED_TTL_SECONDS`). That route only ever finds anything
for chapters created before 2026-08-27 — a job submitted since has no
page images in the bucket at all (§4.8 of the design note) — so on a
bucket with no pre-pivot jobs left, presigning has nothing to sign and
the setting stops mattering.

Generate a **Spaces key** (API → Spaces Keys — *not* a Personal Access
Token; a PAT cannot read bucket objects), scoped to this bucket with
read + write + delete.

**`catalog/mangaplus/` is orphaned and should be deleted.** It held the
pre-built series catalog that `GET /catalog` served: `index.json`,
`titles/{title_id}.json`, and `chapters/{chapter_id}.zip` — the last of
which is archived page images, so this prefix is the one part of the
bucket that is not small. The route, its builder script and every reader
of the prefix were removed on 2026-08-27 (§4.1 of the design note), so
nothing writes it, reads it, or would notice it going.

Delete it from the Spaces console, or with any S3 client pointed at
`https://ams3.digitaloceanspaces.com`. It sits *outside* `prod/` and
`dev/`, so a recursive delete scoped to `catalog/` cannot reach job
artifacts — which is also the reason to scope it explicitly rather than
sweeping the bucket root.

This is the only stored content the pivot orphaned. Job artifacts under
`prod/jobs/` are untouched and still served.

**Both components must set `SVR_DETECTOR` and `SVR_MODEL_REVISION` to the
same values.** The API reads them to answer "which of these pages do you
already have a prediction for" at submit time; the worker reads them to
pick what it loads and where it writes. Disagreement is silent: the API
probes a namespace nothing fills, every page is reported as needed, and
the cross-user cache never hits. Check this whenever either component's
env is edited — `.do/app.yaml` sets them on `ml-worker` only
(`magi_v2_ultra` / `step-12000`), so the `api` component needs them set
in the console to match, or it falls back to the code default `magi_v2`.

Note which revision the worker writes under: the **configured**
`SVR_MODEL_REVISION`, not the revision the loaded model reports about
itself. Those are different values, and the difference is deliberate.
`ModelInfo.revision` on a job's status is what actually got loaded and
reads `unknown` for a stock `magi_v2`, which is the honest answer for
provenance and the wrong one for a cache key — filing predictions under
`unknown` would put them somewhere the API never probes. So a job whose
status card shows `magi_v2 @ unknown` is not evidence of a
misconfiguration. The thing to compare is the two components' env, and
the thing to watch is whether the cache ever hits: a second submission of
the same chapter should come back with an empty `needed_pages`.

**Retiring a model orphans a prediction-cache namespace.** The cross-user
prediction cache lives at `{prefix}preds/{detector}/{revision}/` (§4.8 of
the design doc), and its namespace comes from `SVR_DETECTOR` +
`SVR_MODEL_REVISION` — shared settings both components must agree on.
Changing either starts a fresh, empty namespace; nothing reads or reaps
the old one. After a model upgrade, delete the previous
`preds/{old_detector}/{old_revision}/` prefix once you are sure you will
not roll back to it. Entries are small JSON, so this is hygiene rather
than cost control, but the prefixes accumulate one per retired model.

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

This is the **only** command that should ever be pointed at
`.do/app.yaml`. After the app exists, deploys go through
`scripts/deploy.sh` — see [Shipping a change](#shipping-a-change) for why
re-applying the committed file would break the running app.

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

### 6. Three Google values, if Drive sources are wanted

Connecting a Google Drive folder as a library source (§5.10 of the design
note) needs a Google Cloud project of your own, and **three values out of
it, not one**: an OAuth client id, a Picker developer key, and the
project number. Until all three are set the app still works for local
folders, and the connect panel says "Drive support needs configuration"
instead of sending anyone to an `invalid_client` page or opening a
chooser that grants nothing.

In Google Cloud Console, on a project of your own:

1. **APIs & Services → Library** — enable **both** the **Google Drive
   API** and the **Google Picker API**. The Picker is a separate API and
   a build missing it fails at the chooser, not at sign-in.
2. **OAuth consent screen** — External. What ships asks for
   `drive.file`, which is a **non-sensitive** scope, so the consent
   screen can be taken to **Published** with no verification review and
   no security assessment. Until it is published it is in **Testing**,
   where only accounts listed under **Test users** can grant anything
   and everyone else is blocked with a message about the app not having
   completed Google's verification — so add yourself and anyone else who
   should be able to connect a Drive while it stays there.
3. **Credentials → Create credentials → OAuth client ID → Web
   application.** Under **Authorised JavaScript origins** add
   `http://localhost:5173` for `make dev` and the deployed origin for
   production. There are no redirect URIs to add: the token client hands
   the token back in the page, so nothing is redirected anywhere.
4. **Credentials → Create credentials → API key.** This is the Picker's
   developer key. It is not a secret and is not treated as one — it
   ships in the bundle. Because it does, restricting it by **HTTP
   referrer** to the same origins is worth doing: the referrer
   restriction is what limits who can spend it, and it is the only
   restriction this key is known to want. How the key on Vanga's own
   deployment is restricted is not recorded anywhere, so don't read this
   as a description of it.
5. **The project number** — the numeric one on the Cloud project's
   dashboard, not the project *id*. This is the Picker's app id, and it
   is the value that makes a pick register as a `drive.file` grant
   against your app. Get it wrong and the Picker opens, the user picks,
   and nothing is granted, which then reads like a scope problem rather
   than a wrong number.
6. Set all three constants in
   `apps/web/src/lib/library/gdrive-auth.ts` — `GDRIVE_CLIENT_ID`,
   `GDRIVE_API_KEY`, `GDRIVE_APP_ID` — and rebuild the `web` image. The
   committed tree carries the values of Vanga's own Google project, so
   this repo's builds work as-is; **a fork must replace all three with
   its own project's values**, or its users will be consenting to
   somebody else's Google app. (`isDriveConfigured()` only catches
   `REPLACE_ME`-style placeholders, not inherited real values.) The
   **client secret is not used and must not be pasted anywhere** — this
   is a browser client, and it has no secret in the flow it uses.

**All three are public values, not secrets**, which is why they are
source constants rather than env vars or App Platform settings. A browser
OAuth client id is in the page of every site that uses one; the Picker
developer key is an API key with no secret in it, the kind of value that
is protected by restricting where it may be spent rather than by being
hidden; a project number is not a credential at all. This is the same call as the PostHog project key
(see [Observability](#observability)), and it is also the practical one:
`apps/web` is a static nginx image built once and served to everyone,
with no runtime env plumbing to read a variable from.

**The scope question is settled, and the answer is why no review is
needed.** Until 2026-08-30 what shipped asked for `drive.readonly`, a
**restricted** scope, and publishing under it would have meant Google's
verification review including a CASA security assessment. The escape was
always `drive.file` plus the Picker, held back on one unmeasured point:
whether picking a *folder* grants access to the files underneath it. It
was measured on 2026-08-30 and it does, two levels down, which is exactly
the depth a Series/Chapter library needs, so one pick is one library. If
Google's Picker behaviour ever changes, `GDRIVE_SCOPE` and
`FOLDER_ACQUISITION` in `gdrive-auth.ts` are still the two lines that go
back to `drive.readonly` plus a pasted folder link, and the paste form
and its parser are still in the source for that reason — but going back
means the verification review again (the scope row in §7).

## Shipping a change

### Pushing to the registry does not deploy

This is the thing to internalise first. `make images-push` puts a new
image in DOCR and nothing happens: the app spec pins an immutable
`main-<sha>` tag, so a newly pushed tag sits in the registry
unreferenced until something repoints the spec at it. There is no
webhook wired up — `deploy_on_push` is deliberately not enabled (see
[Push-to-deploy](#push-to-deploy) for the trade-off).

Repointing the spec is what `scripts/deploy.sh` does.

### The three components

Each is independently deployable — they share only the Spaces bucket and
the internal token, so a redeploy of one never restarts the others.

```bash
make deploy-api           # apps/api/Dockerfile  -> DOCR api    -> service `api`
make deploy-web           # apps/web/Dockerfile  -> DOCR web    -> service `web`
make deploy-worker        # apps/worker/Dockerfile -> DOCR worker -> worker `ml-worker`
make deploy               # all three, in ONE rollout
```

Each target builds `linux/amd64`, pushes `main-<short-sha>` **and**
`latest`, then patches the live spec and waits for the rollout. Extra
flags go through `ARGS`:

```bash
make deploy-api ARGS=--yes            # no confirmation prompt
make deploy     ARGS=--dry-run        # print the plan, touch nothing
```

The script is usable directly, which is the better form for anything
non-routine:

```bash
./scripts/deploy.sh web worker        # two components, one rollout
./scripts/deploy.sh api --tag main-bacf8a4    # rollback; no rebuild
./scripts/deploy.sh --help
```

Deploying two components together is one deployment, not two — worth
preferring whenever a change spans them, because App Platform rolls the
whole app forward per deployment.

### Which component does a change belong to

| Changed | Deploy |
|---|---|
| `apps/api/svr_api/**` | api |
| `apps/web/src/**`, `apps/web/public/reader/**` | web |
| `apps/worker/svr_worker/**` | worker |
| `src/svr/**` | api **and** worker — both install the library |
| `svr_api/schemas.py` + `make codegen` | api **and** web |
| `.do/app.yaml` envs/sizing | see [Changing configuration](#changing-configuration) |
| A new model checkpoint | `scripts/upload_model.py`, then worker |

`src/svr/**` is the easy one to get wrong: the API and the worker each
`pip install` the library into their own image, so a change there is
stale in whichever one you skip.

### Never apply the committed spec to the running app

```bash
doctl apps update <app-id> --spec .do/app.yaml    # ← DO NOT
```

`.do/app.yaml` carries `value: REPLACE_ME` for `SVR_SPACES_KEY`,
`SVR_SPACES_SECRET` and `SVR_INTERNAL_TOKEN`. Applying it to the live app
overwrites all three with the literal string `REPLACE_ME`: the API then
refuses to boot and the worker 401s on every claim. The committed file is
for `doctl apps create` and for reading — it is not a deployment input.

`scripts/deploy.sh` avoids this by never sending that file. It fetches
the **live** spec as JSON, where App Platform returns secrets as
`EV[1:…]` ciphertext it can decrypt back, patches only the image tags,
and sends that same document back. The secrets round-trip because they
are never in plaintext at any point.

The JSON form matters: `doctl apps spec get --format yaml` omits secret
values entirely, while `--format json` includes the ciphertext. The
script asserts the fetched spec still contains `SECRET` envs before it
applies anything, so a surprise here aborts rather than strips them.

### Configuration drift is expected

Because deploys patch the live spec, `.do/app.yaml` is a **snapshot of
intent, not a mirror of production** — its pinned tags go stale the first
time you deploy. `make deploy-status` reads the live spec, which is the
truth:

```
Running images (from the live spec)
  web           web:main-a49c150
  api           api:main-a49c150
  ml-worker     worker:main-a49c150

Recent deployments
  ACTIVE      2026-08-14T23:29:22Z  app spec updated

Health
  200  GET /healthz
```

It ends on a real `GET /healthz`, because a deployment reaching `ACTIVE`
only means the container started — not that routes, images and secrets
are all correct.

### Changing configuration

Env vars, instance sizes and routes are *not* handled by the deploy
script; it only touches image tags. To change one:

1. Edit `.do/app.yaml` so the committed intent stays accurate.
2. Apply the same change in the console, **or** patch the live spec the
   way the script does — fetch JSON, edit, apply:

```bash
APP_ID=$(doctl apps list --no-header --format ID,Spec.Name \
         | awk '$2=="smart-vanga-reader"{print $1}')

doctl apps spec get "$APP_ID" --format json \
  | jq '(.workers[] | select(.name=="ml-worker") | .envs[]
         | select(.key=="SVR_WORKER_CONCURRENCY")).value = "3"' \
  | doctl apps update "$APP_ID" --spec - --wait
```

Editing in the console and forgetting step 1 is the common failure — the
next person reads `.do/app.yaml` and believes it.

### Rolling back

Every deploy leaves an immutable `main-<sha>` tag behind, so a rollback
is repointing rather than rebuilding:

```bash
doctl registry repository list-tags api        # pick a known-good tag
./scripts/deploy.sh api --tag main-bacf8a4 --yes
```

`--tag` implies `--no-build`, and the script verifies the tag exists in
that repository before touching the app — repointing at a tag that was
never pushed otherwise leaves the component crash-looping on a pull that
cannot succeed.

Note tags are **per repository**: `main-bacf8a4` existing for `web` says
nothing about `api`, which is only built when the API actually changed.

### Push-to-deploy

App Platform can redeploy automatically when a DOCR tag is pushed:

```yaml
image:
  registry_type: DOCR
  repository: api
  tag: latest
  deploy_on_push:
    enabled: true
```

It is not enabled, and the reason is the `tag` line above. `deploy_on_push`
watches **the tag the spec names**, so it only works against a moving tag
like `latest` — which gives up the property the rest of this setup is
built on: what runs is identified by a commit, and a rollback is "point
at the previous tag" instead of "check out the old commit and rebuild and
hope the build is reproducible". With `latest`, `deploy-status` can only
tell you the app runs `api:latest`, which is not an answer.

Enable it if you want a git-push-shaped workflow and accept that trade.
The middle ground the current setup takes is that `make deploy-api` is
one command that does both halves, and it still pins the sha.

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
on Apple-silicon MPS), so roughly 70 s to detect a 52-page chapter. This
line used to add "+ 40 s download" in front of that; there is no download
stage any more (§6.1 of the design note). With `magi_v2_ultra` a double page
costs about three times a single one: it is detected whole and then once per
half (§4.8). A tall page costs one detection for each page width of its height,
minus one.

Routing: `web` owns `/` as a catch-all and `api` owns the longer
prefixes (`/chapters`, `/jobs`, `/healthz`), which win on longest-prefix
match. `/internal/*` therefore lands on nginx's SPA fallback and the
API's worker endpoints stay unreachable from the internet — the worker
reaches them over the app's internal network.

**The API must stay at `instance_count: 1`.** The job queue lives in
that process's memory, so a second instance owns a second queue and
workers claim from whichever they happen to reach. Replacing
`InMemoryQueue` with a Valkey-backed one is what lifts this.

**`ml-worker` has no such constraint.** Workers are stateless pullers:
scratch is per-job per-container, each fetches its own checkpoint, and
`claim` hands one job to exactly one caller. Continuations rebuild their
working directory from storage (§4.17 of the design note), so any worker
can pick up any chapter — which is the property a second instance needs.
Raise `instance_count` from the **console**, not the committed spec, and
mirror it back into `.do/app.yaml` afterwards.

Autoscaling is a poor fit even where the platform offers it: it triggers
on CPU, and the worker pegs its cores serving a single lone reader, so
the signal says nothing about queue depth. Cold start is also ~60-120s
(image pull, ~174 MB of checkpoint, model warm-up). Scale by hand off
the `depth` field in the `internal.claim` log line instead.

**Two components, one deploy.** `api` and `ml-worker` share the
`WorkerDirective` contract, so ship them together. A rolling window with
an old worker against a new API degrades to `worker.report.unreadable`
and recovers on its own, but do not split them deliberately.

## Local rehearsal

`docker compose up --build` runs the same two images against the real
bucket under the `dev/` prefix. This covers everything except App
Platform's router.

## Abuse protection

Submissions are limited to `SVR_SUBMIT_LIMIT` per client per
`SVR_SUBMIT_WINDOW_SECONDS` (10/hour), the queue's **fresh** lane is
capped at `SVR_MAX_QUEUE_DEPTH` (503 past it), a submission may declare
at most `SVR_MAX_PAGES_PER_CHAPTER` pages (400, 422 past it), and bodies
over `SVR_MAX_REQUEST_BYTES` (256 KiB) are refused with 413 before being
buffered.

Page uploads are the exception to that last cap, and the exception is
deliberate: `PUT /chapters/{id}/pages/{hash}` is bulk by nature and gets
`SVR_MAX_PAGE_BYTES` (16 MiB) instead, matched on the request path in the
body-size middleware. It is also **not** rate limited, because one
chapter is one submission and hundreds of uploads — the submission
limiter counted that client once already. The ceiling a single client can
push is therefore its submission budget times the page and size caps, not
an unbounded stream.

The limiter is a token bucket, not a fixed window: the two settings
combine into a refill rate (10/3600 = one token every 6 minutes) against
a burst of 10. Pasting a few chapters at once is fine; emptying the
bucket then costs 6 minutes per submission, with no hourly reset. It is
per-process memory, so a restart clears every bucket.

None of these caps are in `.do/app.yaml`, nor are the two scheduling
knobs `SVR_JOB_ABANDONED_SECONDS` (45) and `SVR_MAX_HANDOFFS_PER_JOB` (3)
(§4.16 / §4.17 of the design note). They all run on their code defaults,
so changing one in production means editing the default and shipping
`make deploy-api`, not a console tweak. Adding one to the spec is not a
shortcut either: applying that file to the running app wipes the three
secrets (see above).

**Retention is deliberately absent.** A chapter averages 10 MB and the
$5 Spaces plan includes 250 GiB — about 27,000 chapters — while a single
worker at ~7 min/chapter would need months of continuous saturation to
fill it. Storage is not the pressure point; the in-memory queue is.

Uploads no longer add to that. This paragraph carried a caveat for one
increment — page bytes sat in `uploads/` with nothing to remove them, and
were expected to be duplicated again as per-job page images — and neither
half survived. The worker deletes `uploads/{jobId}/` when a job reaches
`ready` or fails with a verdict, and it never republishes the images at
all, so what a finished chapter leaves behind is its predictions and its
manifest. What does grow monotonically is the cross-user prediction cache
under `{prefix}preds/`, which is small JSON per page and is *meant* to
outlive every job that filled it.

**`SVR_TRUSTED_PROXY_HOPS` is load-bearing and fails open.** The client
IP is read that many entries from the right of `X-Forwarded-For`. On App
Platform the chain arrives as `client, cloudflare-edge` — Cloudflare
appends the real client IP, the platform ingress appends Cloudflare's —
so the correct value is **2**. Set it wrong and every request keys on a
per-request edge address, giving each its own bucket and silently
disabling the limit. The `chapters.submit` log line prints both the raw
chain and the resolved client, so this is checkable rather than assumed:

```json
{"event": "chapters.submit", "client": "79.34.13.174", "xff": "79.34.13.174,172.69.68.176", …}
```

Verify after any platform change with 11 rapid submissions — the 11th
should be 429.

## Observability

**Logs.** Both Python components emit one JSON object per line on stdout
(`svr_api/logging.py`, shared by the worker). `SVR_LOG_LEVEL` defaults to
`INFO`; `SVR_LOG_FORMAT` defaults to `json` — set `console` in a local
`.env` for readable `make dev` output. `/healthz` request lines log at
DEBUG so the platform's 10-second probe does not dominate the forwarded
volume. Worker lines carry `job_id` for the life of a job; API lines
carry `request_id`.

**Forwarding.** App Platform forwards container logs to Better Stack
(free tier: 3 GB/mo, 3-day retention, alerts + dashboards). This is
configured **on the live app via the control panel** — Apps →
smart-vanga-reader → Settings → Log Forwarding → Better Stack (Logtail),
using the Source token from Better Stack (Telemetry → Sources, platform
"Digital Ocean"). It is deliberately **not** in `.do/app.yaml`: the spec
is create-time only (see above), and the token is a credential. Forward
the `api` and `ml-worker` components; `web` is nginx noise. If the app is
ever recreated from the spec, log forwarding must be re-added by hand —
alerting going quiet after a recreate is this, not health.

**Alerting.** Lives in Better Stack, on the parsed JSON fields — the
baseline rule is `level=error` (catches `api.unhandled` and worker
failures) with more than 0 matches in 5 minutes.

**Product analytics.** PostHog Cloud EU, browser-side only. The public
project key is hardcoded in `apps/web/src/lib/analytics.ts` (empty key =
no-op, and dev builds never send). No backend involvement.

## Known gaps
- **No retention sweep.** Not needed at current capacity (see above), but
  `prod/` does grow monotonically. When it is added, it must call
  `registry.evict()` as well as deleting objects, or the API keeps
  serving `ready` for chapters that no longer exist.
- **Cold start re-downloads the checkpoint.** App Platform disks are
  ephemeral, so every restart pulls ~174 MB from Spaces. Same region,
  so seconds — but it is on the critical path before the first job.
- ~~**Ingestion is not built.**~~ **Closed.** This bullet read four wrong
  things in turn, kept here because each was the deployment's actual
  state for a while and someone reading old logs will meet them: "URL
  ingestion only; upload support (Phase 3) is not built", then "`POST
  /chapters` answers `503 ingestion_disabled`", then "the worker's
  assembly stage is missing", then "the browser half is not built, so the
  public site has no way to submit a chapter and an idle worker is the
  expected steady state". None hold now. The path is complete end to end:
  the browser unpacks a CBZ or folder and hashes its pages, `POST
  /chapters` negotiates which are wanted, `PUT
  /chapters/{id}/pages/{hash}` takes those bytes, the job queues when the
  last one lands, and the worker assembles the chapter from the uploads
  plus the cross-user prediction cache and panels it (§4.1, §4.5, §5.3,
  §5.9 of the design note). An idle worker is now a symptom again, not a
  design consequence.

  Two things to expect operationally that follow from *where the pages
  live* rather than from anything unfinished. `prod/uploads/` stays small
  and mostly empty: it is swept on `ready` (§4.8), and a chapter that
  overlaps the prediction cache heavily uploads only the pages the cache
  cannot answer — a re-run of a popular chapter can upload nothing at
  all. And **opening a file requires https**, because `crypto.subtle` is
  withheld from insecure origins; the app names that failure, but a
  deployment reached over plain http on a non-localhost hostname cannot
  ingest anything.
- **Hand-deleting a half-panelled job's uploads is recoverable, but
  wasteful.** The worker sweeps `{prefix}uploads/{jobId}/` on `ready`
  and on a failure nobody will retry, and deliberately keeps it on a
  hand-off, an `abandoned` and an `interrupted` — the job is
  re-submittable and those bytes are the only copy of the pages it has
  not reached (§4.8). If a sweep takes them anyway, the resume branch
  re-checks what is still answerable and asks the returning client for
  the missing pages (`needed_pages` is recomputed, not assumed empty),
  so the chapter repairs itself on the next submission. Still: sweep
  `uploads/` only for jobs that are `ready`, and leave everything else
  alone — a kept upload is a page nobody has to re-send.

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
- **Scraping worked from DigitalOcean egress** — 52 pages in 33 s. This
  settled a genuinely open question at the time and then stopped
  mattering. Source fetching was removed on 2026-08-27 (§4.10 of the
  design note), and with it the manual `source-reachability` workflow
  and its probe script, which had been answering the same question from
  an Azure runner as a stand-in for this measurement. The 33 s download
  row above is history, not something to expect.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| API exits at boot | `SVR_INTERNAL_TOKEN` unset |
| API exits with `StorageError` | `SVR_SPACES_KEY`/`SECRET` unset |
| All three secrets suddenly `REPLACE_ME` | `.do/app.yaml` was applied to the live app; re-set them in the console |
| New image pushed but nothing changed | `images-push` does not deploy — run `make deploy` |
| Deployment `ACTIVE` but the fix is missing | changed `src/svr/**` and deployed only one of api/worker |
| `exec format error` in logs | image built without `--platform linux/amd64` |
| `worker.claim.unreachable` in logs | `${api.PRIVATE_URL}` did not resolve |
| Worker 401s on every claim | token differs between the two components |
| `WeightsNotFoundError` at boot | checkpoint not published, or `SVR_MODEL_REVISION` mismatch |
| Jobs stay `queued` forever | no worker running, or it cannot reach the API |
| Job fails `interrupted` seconds after being claimed | a page had neither a cached prediction nor uploaded bytes — the client never finished uploading, or `uploads/{jobId}/` was deleted by hand (see Known gaps) |
| Job fails `internal` before reporting `detecting` | usually a submission whose page names collide by stem; `error.log` names both offenders |
| Every submission asks for every page | `SVR_DETECTOR`/`SVR_MODEL_REVISION` differ between `api` and `ml-worker`, so the cache namespace the API probes is not the one the worker fills |
| Manifest 500s on a `ready` job | artifacts deleted under a running API (see retention gap) |
| Reader says "this chapter's pages aren't on this device" | working as designed — the images live only in the browser that opened the file (§5.9), so a shared link, a second browser or a chapter past the 10-chapter LRU all land here. Nothing server-side to check |
| "Open a chapter" fails immediately, mentioning a secure connection | the site was reached over plain http on a non-localhost host, so `crypto.subtle` is unavailable and pages cannot be hashed |
| Job sits in `downloading`, then fails `abandoned` | the browser stopped uploading — tab closed, or the connection dropped mid-chapter. Re-submitting the same file resumes from whatever landed (§4.9) |
| Every route 404s | missing `preserve_path_prefix: true` — App Platform strips the matched prefix, so /healthz arrives as / |
| Drive connect panel says it needs configuration | at least one of the three Google constants in `gdrive-auth.ts` is still `REPLACE_ME` in the image being served (one-time setup step 6) |
| Drive sign-in is blocked, or the popup refuses to open | the consent screen is in Testing and that Google account is not a listed test user; or the origin being used is not in the client's authorised JavaScript origins |
| Folder chooser never opens, or errors after sign-in | Google Picker API not enabled on the project, or `GDRIVE_API_KEY` is wrong — or, if that key carries a referrer restriction, the origin being served is not covered by it (setup step 6) |
| Folder chooser opens and picks, but the shelf then can't read anything | `GDRIVE_APP_ID` is not the project number, so the pick registered no `drive.file` grant. `connectDriveFolder` asks Drive the folder's name straight after the pick to catch exactly this at connect time rather than at first scan (§5.10) |
| A user's Drive shelf is empty or unreadable, and nothing is in our logs | expected: Drive requests go from their browser to `googleapis.com` and never touch this deployment, so there is nothing server-side to check. Their token, their grant, their folder sharing (§5.10) |
