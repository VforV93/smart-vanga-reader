"""Environment-driven configuration.

All settings are prefixed ``SVR_`` when read from the environment. A
``.env`` file at the current working directory (typically the api
package root) is honoured; see ``.env.example`` for the full list of
knobs.

:class:`StorageSettings` holds the fields both deployables need — the
API serves artifacts, the worker writes them, both log into the same
collected stream, and both must agree on the prediction-cache namespace
(detector + model revision) — so ``svr_worker`` can inherit it rather
than restating that wiring and drifting from it. The knobs for *loading*
a model stay in the worker: the API names the model, it never imports it.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from svr.core.paths import anchor_to_repo
from svr_api.logging import LogFormat


class StorageSettings(BaseSettings):
    """What both deployables need: artifact-storage wiring and logging."""

    # ── Data on disk ─────────────────────────────────────────────
    data_dir: Path = Field(
        default=Path("data"),
        description=(
            "Local root. Holds the worker's scratch directory, and the "
            "durable artifacts too when storage=local."
        ),
    )

    # ── Artifact storage ─────────────────────────────────────────
    # `spaces` is the real backend and is meant to be used in dev as
    # well as prod (separated by storage_prefix), so the deployed S3
    # path is never the first time that code runs. `local` exists for
    # the offline case: the test suite and credential-less `make dev`.
    storage: Literal["local", "spaces"] = Field(
        default="local",
        description="Artifact backend. `spaces` requires the SVR_SPACES_* keys.",
    )
    storage_prefix: str = Field(
        default="",
        description=(
            "Key prefix isolating environments inside one bucket — e.g. "
            "`dev/` locally, `prod/` deployed. Normalised to end with `/`."
        ),
    )
    spaces_bucket: str = Field(
        default="smart-vanga-reader",
        description="DigitalOcean Spaces bucket name.",
    )
    spaces_region: str = Field(
        default="ams3",
        description="Spaces region slug.",
    )
    spaces_endpoint: str = Field(
        default="https://ams3.digitaloceanspaces.com",
        description="Region endpoint (not the bucket-scoped origin).",
    )
    spaces_key: str | None = Field(
        default=None,
        description="Spaces access key ID. Secret — never commit.",
    )
    spaces_secret: str | None = Field(
        default=None,
        description="Spaces secret access key. Secret — never commit.",
    )

    # ── Model identity ───────────────────────────────────────────
    # Shared, though only the worker loads a model: these two names
    # namespace the cross-user prediction cache
    # (preds/{detector}/{revision}/{page_hash}.json), and the API needs
    # them to answer "which pages already have predictions" at submit
    # time. One definition here means the namespace the API checks and
    # the one the worker fills cannot drift. Changing either value
    # starts a fresh cache namespace; the old prefix needs a documented
    # cleanup (see docs/deployment.md).
    detector: Literal["magi_v2", "magi_v2_ultra", "magi_v3", "magi_v3_vanilla"] = Field(
        default="magi_v2",
        description="Detector backend: loaded by the worker, named by the API.",
    )
    model_revision: str = Field(
        default="step-12000",
        description=(
            "Checkpoint identifier under models/{detector}/{revision}/ in "
            "storage, and the second segment of the prediction-cache "
            "namespace. Distinct from ModelInfo.revision, which is the "
            "model's self-report and reads `unknown` for stock weights."
        ),
    )

    # ── Logging ──────────────────────────────────────────────────
    # Shared, because the deployed log stream is one stream: App
    # Platform forwards both components' stdout to the same collector,
    # so they have to agree on the format.
    log_level: str = Field(
        default="INFO",
        description="Root log level (DEBUG/INFO/WARNING/ERROR).",
    )
    log_format: LogFormat = Field(
        default="json",
        description=(
            "`json` — one object per line, what the log collector parses. "
            "`console` — colourised human output for `make dev`."
        ),
    )

    model_config = SettingsConfigDict(
        env_prefix="SVR_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @field_validator("storage_prefix", mode="after")
    @classmethod
    def _normalize_prefix(cls, value: str) -> str:
        """Guarantee a trailing ``/`` so key joins are plain concatenation.

        ``SVR_STORAGE_PREFIX=dev`` and ``dev/`` must mean the same thing —
        getting this wrong silently writes to ``devjobs/…``.
        """
        if value and not value.endswith("/"):
            return value + "/"
        return value

    @field_validator("data_dir", mode="after")
    @classmethod
    def _resolve_relative_to_repo_root(cls, value: Path) -> Path:
        """Anchor relative paths to the repo root, not the process cwd.

        ``dev-api`` runs uvicorn from ``apps/api/``, so a bare relative
        path like ``data`` would otherwise resolve to ``apps/api/data``
        depending on who started the process.
        """
        return anchor_to_repo(value)  # type: ignore[return-value]


class Settings(StorageSettings):
    presigned_ttl_seconds: int = Field(
        default=3600,
        gt=0,
        description="Lifetime of presigned page-image URLs handed to the reader.",
    )

    # ── Worker handoff ───────────────────────────────────────────
    internal_token: str | None = Field(
        default=None,
        description=(
            "Shared bearer token guarding /internal/*. Required — the API "
            "refuses to boot without it, since an open queue endpoint lets "
            "anyone drain jobs or forge progress. Generate with "
            "`openssl rand -hex 32`."
        ),
    )
    claim_wait_max_seconds: float = Field(
        default=30.0,
        gt=0.0,
        description=(
            "Upper bound on a worker's long-poll hold time. Caps whatever "
            "the worker asks for, so one cannot pin a connection open."
        ),
    )

    # ── Stale job reaping ────────────────────────────────────────
    # The queue is in-process, so a worker killed mid-job (a redeploy
    # terminating a container that holds a claim) leaves the job in a
    # non-terminal state with nothing to finish it. These bound how long
    # that can go unnoticed. The threshold must exceed the worker's
    # longest silence, which per-page detection progress keeps small.
    job_stale_seconds: float = Field(
        default=180.0,
        gt=0.0,
        description=(
            "Silence after which a claimed job is presumed abandoned and "
            "failed as `interrupted`."
        ),
    )
    reap_interval_seconds: float = Field(
        default=30.0,
        gt=0.0,
        description="How often to scan for abandoned jobs.",
    )

    # ── Abandoned job skipping ───────────────────────────────────
    # The reaper above catches a job whose *worker* went away. This
    # catches the opposite: a job whose *reader* went away. A chapter
    # costs minutes of the worker's only CPU, so one nobody has open is
    # what queues the next reader behind it.
    #
    # Two things bound the value from below, and both matter more than
    # the CPU saved by shaving it:
    #
    #   * The worker only unwinds at a *batch boundary*, and a batch is
    #     ~28-36s in production. Below one batch time you stop work at
    #     the same boundary a larger value would — no gain, more risk.
    #   * The signal is a held-open connection, which also drops when the
    #     client's network does: a cellular handoff, a lift, a tunnel,
    #     a sleeping laptop. EventSource reconnects in ~3s, but only once
    #     connectivity returns, and this is a mobile-first reader.
    #
    # The costs are asymmetric. Too high wastes up to a batch or two of
    # one worker slot; too low takes a chapter away from someone who
    # never left. Err high.
    #
    # (90 was the original value, sized to clear the ~60s floor that a
    # background tab's throttled poll timer imposed. Both the status card
    # and the reader hold streams now, so that constraint is gone.)
    job_abandoned_seconds: float = Field(
        default=45.0,
        gt=0.0,
        description=(
            "Idle time after which a job is presumed abandoned: skipped at "
            "claim, or preempted mid-run. Idle means no live SSE subscriber "
            "and no status, manifest or page request. "
            "Roughly 1.5 detection batches at the measured 5.5-7.2 s/page — "
            "see the note above on why lower buys little."
        ),
    )

    # ── Hand-off scheduling ──────────────────────────────────────
    # A chapter opens on its first detection batch and fills in
    # underneath the reader afterwards, so a fresh submission outranks
    # the remaining batches of one someone is already reading. The cap
    # bounds the other side of that: without it, a steady arrival of
    # fresh work could displace one chapter forever and it would sit
    # half-panelled under a reader who is still there.
    max_handoffs_per_job: int = Field(
        default=3,
        ge=0,
        description=(
            "How many times one job may be asked to give its remaining "
            "batches back. Past this it runs to completion regardless of "
            "what is waiting. 0 disables hand-offs entirely."
        ),
    )

    # ── Abuse protection ─────────────────────────────────────────
    # The app is public and one submission costs minutes of CPU. These
    # protect the queue (unbounded, in-process memory) and the worker,
    # not storage — the bucket has room for ~27k chapters and the single
    # worker is too slow to fill it.
    submit_limit: int = Field(
        default=10,
        ge=1,
        description="Submissions allowed per client within submit_window_seconds.",
    )
    submit_window_seconds: float = Field(
        default=3600.0,
        gt=0.0,
        description="Refill window for the submission budget.",
    )
    max_queue_depth: int = Field(
        default=50,
        ge=1,
        description=(
            "Jobs allowed to wait at once. Past this, submissions are "
            "rejected with 503 rather than growing the queue without bound."
        ),
    )
    trusted_proxy_hops: int = Field(
        default=2,
        ge=1,
        description=(
            "Appending proxies in front of this app; the client IP is read "
            "that many entries from the right of X-Forwarded-For. Measured "
            "as 2 on App Platform: Cloudflare appends the client IP, then "
            "the platform ingress appends Cloudflare's. Wrong values fail "
            "open — check the chapters.submit log line."
        ),
    )
    max_pages_per_chapter: int = Field(
        default=400,
        ge=1,
        description=(
            "Pages one submission may declare. A long chapter is ~60 and "
            "a fat omnibus volume ~300, so 400 is well clear of real "
            "content while bounding what a single POST can commit the "
            "worker to — every page past the cache is minutes of CPU."
        ),
    )
    max_page_bytes: int = Field(
        default=16 * 1024 * 1024,
        gt=0,
        description=(
            "Per-page upload cap. A 2000x3000 scan is ~1-3 MB as JPEG or "
            "WebP and ~8 MB as a lossless PNG, so 16 MiB accepts anything "
            "a real page can be while refusing an archive uploaded whole."
        ),
    )
    max_request_bytes: int = Field(
        default=256 * 1024,
        gt=0,
        description=(
            "Body cap for every request *except* a page upload, which is "
            "bulk by nature and gets max_page_bytes instead. Sized by the "
            "largest of the rest: the negotiation body, which carries "
            "max_pages_per_chapter page descriptors at roughly 120 bytes "
            "each plus their filenames. 64 KiB was the old value and left "
            "a 400-page submission with long filenames failing as "
            "`request_too_large` — a limit sized before there was "
            "anything to size it against."
        ),
    )

    # ── SSE ──────────────────────────────────────────────────────
    sse_tick_hz: float = Field(
        default=2.0,
        gt=0.0,
        description="Max Hz for progress events emitted to SSE subscribers.",
    )

    # ── CORS (dev only; prod is same-origin) ─────────────────────
    cors_origins: list[str] = Field(
        default_factory=lambda: ["http://localhost:5173"],
        description="Allowed CORS origins. Only used in dev.",
    )


@lru_cache
def get_settings() -> Settings:
    """Cached settings singleton. Cleared in tests via ``get_settings.cache_clear()``."""
    return Settings()
