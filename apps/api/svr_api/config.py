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

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # ── Data on disk ─────────────────────────────────────────────
    data_dir: Path = Field(
        default=Path("data"),
        description="Root directory for job artifacts (data/jobs/{id}/…).",
    )

    # ── Detector ─────────────────────────────────────────────────
    device: Literal["auto", "cuda", "mps", "cpu"] = Field(
        default="auto",
        description="Torch device passed to MagiV2Predictor.",
    )
    upsample: float = Field(
        default=1.0,
        ge=0.25,
        le=4.0,
        description="MagiV2Predictor upsample factor.",
    )
    warm_model: bool = Field(
        default=True,
        description=(
            "If true, load Magi v2 into memory during FastAPI lifespan startup "
            "so the first user request doesn't pay the cold-start cost. Set "
            "to false for fast dev iteration when the model isn't needed."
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


@lru_cache
def get_settings() -> Settings:
    """Cached settings singleton. Cleared in tests via ``get_settings.cache_clear()``."""
    return Settings()
