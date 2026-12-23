"""Labeler configuration, read from ``apps/labeler/.env``."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from svr.core.paths import REPO_ROOT, anchor_to_repo


class LabelerSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="SVR_LABELER_",
        # Anchored, so the CLI finds its settings from any working directory.
        env_file=REPO_ROOT / "apps/labeler/.env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    model: str = "claude-opus-5-6"
    effort: str = "medium"
    sam_model: str = "facebook/sam2.1-hiera-large"
    eval_labels_dir: Path = Path("data/labels/mha/chapter-1")
    eval_pages_dir: Path = Path("data/raw/mha/chapter-1")
    predictions_dir: Path = Path("data/predictions")
    output_dir: Path = Path("data/claude-labels")

    @field_validator(
        "eval_labels_dir", "eval_pages_dir", "predictions_dir", "output_dir", mode="after"
    )
    @classmethod
    def _anchor(cls, value: Path) -> Path | None:
        return anchor_to_repo(value)


@lru_cache
def get_settings() -> LabelerSettings:
    return LabelerSettings()
