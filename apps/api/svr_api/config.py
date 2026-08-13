"""Environment-driven configuration.

All settings are prefixed ``SVR_`` when read from the environment. A
``.env`` file at the current working directory (typically the api
package root) is honoured; see ``.env.example`` for the full list of
knobs.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from svr.core.paths import anchor_to_repo


class Settings(BaseSettings):
    # ── Data on disk ─────────────────────────────────────────────
    data_dir: Path = Field(
        default=Path("data"),
        description="Root directory for job artifacts (data/jobs/{id}/…).",
    )

    # ── Detector ─────────────────────────────────────────────────
    # Default is `magi_v2` because production serves inference on CPU
    # and the v3 autoregressive decoder is too slow there for
    # interactive reads. Override to v3 on a GPU box.
    # `magi_v3` = fine-tuned adapter from SVR_MAGI_V3_ADAPTER.
    # `magi_v3_vanilla` = stock magiv3 with its native taxonomy — much
    #     faster than the adapter (fewer boxes) but no balloon / sfx.
    # `magi_v2_ultra` = fully fine-tuned ConditionalDETR from
    #     SVR_MAGI_V2_ULTRA_WEIGHTS. Emits panel/text/character/tail/
    #     face/balloon/sfx directly with no TrOCR/crop-embedder pass —
    #     faster than stock magi_v2 on CPU and richer taxonomy.
    detector: Literal["magi_v2", "magi_v2_ultra", "magi_v3", "magi_v3_vanilla"] = Field(
        default="magi_v2",
        description="Which detector backend to load at startup.",
    )
    device: Literal["auto", "cuda", "mps", "cpu"] = Field(
        default="auto",
        description="Torch device passed to the predictor.",
    )
    upsample: float = Field(
        default=1.0,
        ge=0.25,
        le=4.0,
        description="MagiV2Predictor upsample factor (ignored for magi_v3/magi_v2_ultra).",
    )
    magi_v2_ultra_weights: Path | None = Field(
        default=Path("models/finetune/magi-v2-ultra-merged-v2/step-12000"),
        description=(
            "HF save dir for the fine-tuned magi_v2_ultra ConditionalDETR "
            "(written by `svr-finetune train-magiv2`). Ignored when "
            "detector != magi_v2_ultra. Default is the current best "
            "checkpoint (see docs/magi-v2-ultra-eval.md)."
        ),
    )
    magi_v2_ultra_score_threshold: float = Field(
        default=0.3,
        ge=0.0,
        le=1.0,
        description="DETR classification-score cutoff for magi_v2_ultra predictions.",
    )
    magi_v3_adapter: Path | None = Field(
        default=Path("models/finetune/magiv3-svr-v2/final/language_model"),
        description=(
            "LoRA adapter dir for magi_v3. None = stock magiv3 with native "
            "prompt (panel/text/character/tail). Ignored unless detector=magi_v3."
        ),
    )
    magi_v3_dtype: Literal["auto", "fp16", "bf16", "fp32"] = Field(
        default="auto",
        description="Torch dtype for magi_v3. Ignored unless detector=magi_v3.",
    )
    magi_v3_num_beams: int = Field(
        default=3,
        ge=1,
        description="Beam width for magi_v3 decoding.",
    )
    warm_model: bool = Field(
        default=True,
        description=(
            "If true, load the detector into memory during FastAPI lifespan "
            "startup so the first user request doesn't pay the cold-start "
            "cost. Set to false for fast dev iteration when the model isn't "
            "needed."
        ),
    )

    # ── URL / source validation ──────────────────────────────────
    allowed_hosts: set[str] = Field(
        default_factory=lambda: {"mangakatana.com", "www.mangakatana.com"},
        description="Host allowlist for the MangaKatana connector.",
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

    model_config = SettingsConfigDict(
        env_prefix="SVR_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @field_validator("data_dir", "magi_v3_adapter", "magi_v2_ultra_weights", mode="after")
    @classmethod
    def _resolve_relative_to_repo_root(cls, value: Path | None) -> Path | None:
        """Anchor relative paths to the repo root, not the process cwd.

        ``dev-api`` runs uvicorn from ``apps/api/``, so a bare relative
        path like ``models/...`` would otherwise resolve to
        ``apps/api/models/...`` and silently fail to load.
        """
        return anchor_to_repo(value)


@lru_cache
def get_settings() -> Settings:
    """Cached settings singleton. Cleared in tests via ``get_settings.cache_clear()``."""
    return Settings()
