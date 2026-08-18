"""Fetch model weights from object storage on worker boot.

The fine-tuned checkpoints live only on the machine that trained them —
``models/`` is git-ignored, so a deployed container has no way to reach
them. This syncs a checkpoint out of Spaces into a local cache the
detector can load from.

Keys are **prefix-free** (``models/{detector}/{revision}/…``, not
``dev/models/…``): one copy serves every environment, since a checkpoint
is immutable and identified by its revision.

App Platform disks are ephemeral, so this pull repeats on every restart
and redeploy. Same-region that is seconds-to-a-minute for a few hundred
MB, but it is a real cold-start cost and the reason ``warm_model``
defaults to true — pay it at boot, not on a user's first chapter.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import structlog
from svr_api.storage import Storage

logger = structlog.get_logger(__name__)

MODELS_ROOT = "models/"


class WeightsNotFoundError(RuntimeError):
    """No objects exist under the requested checkpoint prefix."""


def weights_prefix(name: str, revision: str) -> str:
    return f"{MODELS_ROOT}{name}/{revision}/"


def ensure_local_weights(
    *,
    storage: Storage,
    name: str,
    revision: str,
    cache_root: Path,
) -> Path:
    """Return a local directory holding the checkpoint, downloading it once.

    Idempotent: a populated cache directory is reused as-is. Downloads
    land in a sibling temp directory and are moved into place only once
    every file has arrived, so an interrupted sync can never leave a
    half-checkpoint that the next boot would happily try to load.
    """
    dest = cache_root / name / revision
    if dest.is_dir() and any(dest.iterdir()):
        logger.info("weights.cache_hit", path=str(dest))
        return dest

    prefix = weights_prefix(name, revision)
    keys = list(storage.list_prefix(prefix))
    if not keys:
        raise WeightsNotFoundError(
            f"no objects under {prefix!r} — upload the checkpoint first with "
            f"`python scripts/upload_model.py --name {name} --revision {revision} "
            f"--source-dir <local checkpoint>`"
        )

    staging = cache_root / f".{name}-{revision}.partial"
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True, exist_ok=True)

    logger.info("weights.download", prefix=prefix, files=len(keys))
    try:
        for key in keys:
            relative = key[len(prefix) :]
            if not relative:  # a marker object for the prefix itself
                continue
            storage.download_to(key, staging / relative)
        dest.parent.mkdir(parents=True, exist_ok=True)
        staging.rename(dest)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise

    logger.info("weights.ready", path=str(dest))
    return dest
