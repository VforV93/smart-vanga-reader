"""Worker configuration.

Inherits the storage block from :class:`svr_api.config.StorageSettings`
so bucket wiring cannot drift between the two deployables, and adds what
only the worker needs: where the API is, and how much CPU to use.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from svr_api.config import StorageSettings

from svr.core.paths import anchor_to_repo


class WorkerSettings(StorageSettings):
    # ── API handoff ──────────────────────────────────────────────
    api_base_url: str = Field(
        default="http://localhost:8000",
        description="Base URL of the API this worker claims jobs from.",
    )
    internal_token: str | None = Field(
        default=None,
        description=(
            "Shared bearer token for /internal/*. Must match the API's "
            "SVR_INTERNAL_TOKEN; the worker refuses to start without it."
        ),
    )
    claim_wait_seconds: float = Field(
        default=25.0,
        gt=0.0,
        description=(
            "How long each long-poll holds open. Below the API's own cap "
            "and well below typical proxy idle timeouts."
        ),
    )
    reconnect_backoff_seconds: float = Field(
        default=5.0,
        gt=0.0,
        description="Pause before retrying after the API is unreachable.",
    )

    # ── CPU budget ───────────────────────────────────────────────
    # These two multiply. Four concurrent jobs each spawning eight torch
    # threads is 32 threads fighting over a 2-vCPU box, which is slower
    # than running them one at a time (§10 of the deployment note).
    # Start conservative; raise only against measurements.
    worker_concurrency: int = Field(
        default=1,
        ge=1,
        description="Jobs processed simultaneously by this worker process.",
    )
    model_threads: int = Field(
        default=2,
        ge=1,
        description=(
            "Torch intra-op threads per process (torch.set_num_threads + "
            "OMP_NUM_THREADS). Applied before the model loads."
        ),
    )

    # ── Page assembly ────────────────────────────────────────────
    download_concurrency: int = Field(
        default=6,
        ge=1,
        description=(
            "Storage reads in flight while a job's pages are assembled "
            "into scratch — one per page, either a cached prediction or "
            "the client's uploaded image. Network-bound, so this does "
            "not compete with the model threads above. Named for the "
            "third-party page fetches it used to bound (retired "
            "2026-08-27); the reasoning carried over unchanged, since "
            "these are the same round-trips against a different host."
        ),
    )

    # ── Detector ─────────────────────────────────────────────────
    # `detector` and `model_revision` moved UP into StorageSettings
    # (2026-08-27): they name the cross-user prediction-cache namespace,
    # which the API must be able to check at submit time, so both
    # processes need one definition. Everything else about *loading*
    # the model stays here — the API still never imports torch.
    # Default is `magi_v2` because the deployment target is CPU and
    # v3's autoregressive decoder is too slow there for interactive
    # reads.
    device: Literal["auto", "cuda", "mps", "cpu"] = Field(
        default="auto",
        description="Torch device passed to the predictor.",
    )
    upsample: float = Field(
        default=1.0,
        ge=0.25,
        le=4.0,
        description="MagiV2Predictor upsample factor (ignored for v3/ultra).",
    )
    # Raw Magi occasionally emits the same bubble twice with slightly
    # different boxes, which the reader renders as two near-identical
    # covers. These feed MagiV2Predictor's postprocess; the library keeps
    # them off by default for a fair raw baseline, so the worker is where
    # the production values live. None disables a pass.
    magi_v2_text_nms_iou: float | None = Field(
        default=0.5,
        ge=0.0,
        le=1.0,
        description=(
            "Per-class NMS IoU for magi_v2 text-family boxes. Duplicate "
            "detections of one bubble overlap far above this; distinct "
            "neighbouring bubbles stay below it."
        ),
    )
    magi_v2_text_containment: float | None = Field(
        default=0.8,
        ge=0.0,
        le=1.0,
        description=(
            "Nested-duplicate suppression for magi_v2 text-family boxes: "
            "drop the smaller box when this fraction of it lies inside a "
            "larger one. Catches shifted duplicates whose IoU is too low "
            "for NMS."
        ),
    )
    detect_batch_size: int = Field(
        default=5,
        ge=1,
        description=(
            "Pages detected per batch. The manifest is republished after "
            "each batch, so this is how long a reader waits before the "
            "chapter opens — and how coarse the progress bar looks. Small "
            "batches open sooner but pay the per-call overhead more often."
        ),
    )
    magi_v2_ultra_weights: Path | None = Field(
        default=Path("models/finetune/magi-v2-ultra-merged-v2/step-12000"),
        description=(
            "HF save dir for the fine-tuned magi_v2_ultra ConditionalDETR. "
            "Ignored when detector != magi_v2_ultra, and when "
            "model_source=spaces (the checkpoint is fetched instead)."
        ),
    )

    # ── Weight distribution ──────────────────────────────────────
    # `models/` is git-ignored, so a deployed container has no local
    # copy of a fine-tuned checkpoint. `spaces` fetches it on boot;
    # `local` reads the path above, which is what a dev machine that
    # trained the model wants.
    model_source: Literal["local", "spaces"] = Field(
        default="local",
        description="Where fine-tuned weights come from.",
    )
    model_cache_dir: Path = Field(
        default=Path("data/models"),
        description=(
            "Local cache for downloaded checkpoints. Ephemeral on App "
            "Platform, so expect a re-download on every restart."
        ),
    )
    magi_v2_ultra_score_threshold: float = Field(
        default=0.3,
        ge=0.0,
        le=1.0,
        description="DETR score cutoff for magi_v2_ultra predictions.",
    )
    magi_v3_adapter: Path | None = Field(
        default=Path("models/finetune/magiv3-svr-v2/final/language_model"),
        description="LoRA adapter dir for magi_v3. Ignored otherwise.",
    )
    magi_v3_dtype: Literal["auto", "fp16", "bf16", "fp32"] = Field(
        default="auto",
        description="Torch dtype for magi_v3.",
    )
    magi_v3_num_beams: int = Field(
        default=3,
        ge=1,
        description="Beam width for magi_v3 decoding.",
    )
    warm_model: bool = Field(
        default=True,
        description=(
            "Load the detector at startup rather than on the first claimed "
            "job, so no user waits out the cold start. Set false for fast "
            "dev iteration on the claim loop itself."
        ),
    )

    @field_validator(
        "magi_v3_adapter", "magi_v2_ultra_weights", "model_cache_dir", mode="after"
    )
    @classmethod
    def _anchor_model_paths(cls, value: Path | None) -> Path | None:
        """Resolve relative weight paths against the repo root.

        The worker may be started from anywhere; a bare ``models/...``
        must not silently resolve to a directory that doesn't exist and
        fail deep inside a model load.
        """
        return anchor_to_repo(value)

    @property
    def scratch_dir(self) -> Path:
        """Disposable working directory for in-flight jobs.

        The detectors need real files, so a job assembles its pages onto
        local disk and uploads each stage's output to storage as it
        completes. Nothing under here survives the job.
        """
        return self.data_dir / "scratch"


@lru_cache
def get_worker_settings() -> WorkerSettings:
    """Cached settings singleton. Cleared in tests via ``cache_clear()``."""
    return WorkerSettings()
