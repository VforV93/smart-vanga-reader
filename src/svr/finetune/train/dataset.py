"""Torch Dataset over the prepared Manga109-s (+ optional MS92) corpus.

Each sample is a ``(PIL.Image, list[box_dict])`` pair. Box dicts follow
the on-disk schema written by ``svr.finetune.prepare.manga109s``::

    {"cls": "panel"|"text"|"character"|"face"|"sfx", "xyxy": [x1,y1,x2,y2]}

If an MS92 overlay directory is provided, its balloon boxes for the
same ``<Book>__<NNN>`` key are unioned in (adds ``"cls": "balloon"``).
Pages without any boxes in ``CLASS_ORDER`` are dropped upfront so the
LM never sees an empty target string (it would still be valid but
trains nothing).

Collation is delegated to :class:`Magi3Collator` in ``model.py`` — that
lives with the processor because it needs the tokenizer, so the two are
tightly coupled and best kept side-by-side.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from svr.finetune.train.format import CLASS_TAG


@dataclass
class Manga109sTrainConfig:
    data_root: Path                       # <root>/labels/*.json + <root>/images/*.jpg
    ms92_root: Path | None = None         # <root>/labels/*.json (balloon overlay only)
    limit: int | None = None              # cap for smoke tests
    seed: int = 0                         # for the shuffle+split


class Manga109sDataset:
    """Simple list-backed dataset.

    We keep it non-torch-typed (duck typing) so users without ``torch``
    installed can still import ``svr.finetune.train.dataset`` for
    inspection. The training loop wraps it in ``torch.utils.data.DataLoader``.
    """

    def __init__(self, samples: list[dict]) -> None:
        self._samples = samples

    def __len__(self) -> int:
        return len(self._samples)

    def __getitem__(self, idx: int) -> dict:
        sample = self._samples[idx]
        image = Image.open(sample["image_path"]).convert("RGB")
        return {
            "image": image,
            "boxes": sample["boxes"],
            "image_path": str(sample["image_path"]),
        }


def _load_ms92_index(ms92_root: Path) -> dict[str, list[dict]]:
    """Return {stem: [balloon_box_dict, ...]} keyed by <Book>__<NNN>."""
    if not (ms92_root / "labels").is_dir():
        return {}
    idx: dict[str, list[dict]] = {}
    for jp in (ms92_root / "labels").glob("*.json"):
        data = json.loads(jp.read_text())
        idx[jp.stem] = data.get("boxes", [])
    return idx


def load_samples(cfg: Manga109sTrainConfig) -> list[dict]:
    """Build the full sample list (image path + box list) from disk."""
    labels_dir = cfg.data_root / "labels"
    images_dir = cfg.data_root / "images"
    if not labels_dir.is_dir():
        raise FileNotFoundError(f"labels/ not found under {cfg.data_root}")
    if not images_dir.is_dir():
        raise FileNotFoundError(f"images/ not found under {cfg.data_root}")

    ms92_index = _load_ms92_index(cfg.ms92_root) if cfg.ms92_root else {}

    samples: list[dict] = []
    for jp in sorted(labels_dir.glob("*.json")):
        payload = json.loads(jp.read_text())
        boxes = list(payload.get("boxes", []))

        overlay = ms92_index.get(jp.stem)
        if overlay:
            boxes.extend(overlay)

        # Filter to classes we actually supervise, and drop empty pages.
        boxes = [b for b in boxes if b.get("cls") in CLASS_TAG]
        if not boxes:
            continue

        image_name = payload["image"]
        image_path = images_dir / image_name
        if not image_path.exists():
            continue

        samples.append({"image_path": image_path, "boxes": boxes})

    if cfg.limit is not None:
        rng = random.Random(cfg.seed)
        rng.shuffle(samples)
        samples = samples[: cfg.limit]

    return samples


def train_val_split(
    samples: list[dict], val_fraction: float, seed: int
) -> tuple[list[dict], list[dict]]:
    """Deterministic split. Val gets the first ``val_fraction`` after shuffle."""
    if not 0.0 <= val_fraction < 1.0:
        raise ValueError(f"val_fraction must be in [0, 1), got {val_fraction}")
    if val_fraction == 0.0:
        return samples, []
    rng = random.Random(seed)
    order = list(range(len(samples)))
    rng.shuffle(order)
    val_n = max(1, int(round(len(samples) * val_fraction)))
    val_idx = set(order[:val_n])
    train, val = [], []
    for i, s in enumerate(samples):
        (val if i in val_idx else train).append(s)
    return train, val
