"""Torch Dataset + collator for the magi_v2_ultra fine-tune.

Emits HF-shaped batches ready for ``ConditionalDetrForObjectDetection.forward``.
Sample-list construction mirrors :mod:`svr.finetune.train.dataset` (same
Manga109-s + MS92 layout) but with two differences:

* Filters by :data:`CLASS_ORDER` from :mod:`magiv2_format` — includes
  ``face``, ``balloon``, ``sfx`` (which the magi_v3 map also has) plus
  ``tail`` (which magi_v3's does not).
* Optionally merges a *tail overlay* directory: tails for some or all of
  the corpus's pages, kept apart from its own labels.
* Can mark a class as *unlabelled* for a corpus, so its pages neither
  teach nor penalise that class. Pages the tail overlay covers do teach
  tails.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from svr.finetune.train.magiv2_format import (
    CLASS_ORDER,
    boxes_to_hf_target,
)

_TARGET_CLASSES = frozenset(CLASS_ORDER)


@dataclass
class CorpusSpec:
    """One (data_root + optional overlays) triple.

    Each corpus is scanned independently — that lets us mix corpora that
    have different overlays (e.g. Manga109 unions the MS92 balloon layer,
    Western uses none because magi_v3 already emits balloon direct).
    Tail overlays are per-corpus for the same reason: the Manga109 tail
    pseudo-labels don't cover Western stems.

    ``unlabelled_classes`` names what the corpus never annotated; the loss
    skips those classes on its pages (:mod:`svr.finetune.train.magiv2_loss`).
    With ``tail`` listed, a page that has a file in the tail overlay still
    counts as labelled, even when the file holds no tails: somebody looked.
    """
    data_root: Path
    ms92_root: Path | None = None
    tail_overlay_root: Path | None = None
    unlabelled_classes: tuple[str, ...] = ()


@dataclass
class MagiV2UltraDataConfig:
    """One or more corpora to union at training time."""
    corpora: list[CorpusSpec]
    limit: int | None = None
    seed: int = 0


def _load_overlay_index(root: Path | None) -> dict[str, list[dict]]:
    """``{stem: [box_dict, …]}`` for an overlay dir, or ``{}`` if root is None."""
    if root is None:
        return {}
    if not (root / "labels").is_dir():
        raise FileNotFoundError(f"labels/ not found under overlay {root}")
    idx: dict[str, list[dict]] = {}
    for jp in (root / "labels").glob("*.json"):
        idx[jp.stem] = json.loads(jp.read_text()).get("boxes", [])
    return idx


def _load_corpus(spec: CorpusSpec) -> list[dict]:
    """Scan one corpus + its overlays into sample dicts."""
    labels_dir = spec.data_root / "labels"
    images_dir = spec.data_root / "images"
    if not labels_dir.is_dir():
        raise FileNotFoundError(f"labels/ not found under {spec.data_root}")
    if not images_dir.is_dir():
        raise FileNotFoundError(f"images/ not found under {spec.data_root}")

    unknown = set(spec.unlabelled_classes) - _TARGET_CLASSES
    if unknown:
        raise ValueError(f"unknown unlabelled classes for {spec.data_root}: {sorted(unknown)}")

    ms92_index = _load_overlay_index(spec.ms92_root)
    tail_index = _load_overlay_index(spec.tail_overlay_root)

    samples: list[dict] = []
    for jp in sorted(labels_dir.glob("*.json")):
        payload = json.loads(jp.read_text())
        boxes = list(payload.get("boxes", []))
        boxes.extend(ms92_index.get(jp.stem, []))
        boxes.extend(tail_index.get(jp.stem, []))
        boxes = [b for b in boxes if b.get("cls") in _TARGET_CLASSES]
        if not boxes:
            continue
        unlabelled = tuple(
            c for c in spec.unlabelled_classes if not (c == "tail" and jp.stem in tail_index)
        )
        labelled = {b["cls"] for b in boxes} & set(unlabelled)
        if labelled:
            raise ValueError(f"{jp} has boxes for unlabelled classes: {sorted(labelled)}")

        image_name = payload["image"]
        image_path = images_dir / image_name
        if not image_path.exists():
            continue

        samples.append(
            {
                "image_path": image_path,
                "width": int(payload["width"]),
                "height": int(payload["height"]),
                "boxes": boxes,
                "unlabelled_classes": unlabelled,
            }
        )
    return samples


def load_samples(cfg: MagiV2UltraDataConfig) -> list[dict]:
    """Union every configured corpus into a single sample list.

    Batches from the training loop shuffle across the full list, so
    each batch is a random mix of every corpus — no per-corpus curriculum,
    which is what we want to avoid catastrophic forgetting when we
    layer Western pseudo-labels on top of Manga109.
    """
    samples: list[dict] = []
    for spec in cfg.corpora:
        n_before = len(samples)
        samples.extend(_load_corpus(spec))
        added = samples[n_before:]
        print(f"[data] corpus {spec.data_root}: +{len(added)} pages")
        for cls in spec.unlabelled_classes:
            skipped = sum(cls in s["unlabelled_classes"] for s in added)
            print(f"[data]   {cls}: labelled on {len(added) - skipped}, skipped on {skipped}")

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


class MagiV2UltraDataset:
    """List-backed dataset. Loads the PIL image on demand.

    ``__getitem__`` returns the raw ``(PIL.Image, [box_dict], size)``
    tuple; conversion to HF tensors happens in :class:`MagiV2UltraCollator`
    so image resize/normalize is batched through the processor once
    per training step rather than per sample.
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
            "width": sample["width"],
            "height": sample["height"],
            "unlabelled_classes": sample["unlabelled_classes"],
            "image_path": str(sample["image_path"]),
        }


class MagiV2UltraCollator:
    """Turn a list of samples into the exact kwargs HF's DETR expects.

    HF's ``ConditionalDetrForObjectDetection.forward`` takes:

    * ``pixel_values``: FloatTensor ``[B, 3, H, W]`` (after
      resize/normalize/pad — from the image processor)
    * ``pixel_mask``: LongTensor ``[B, H, W]`` marking real vs padded pixels
    * ``labels``: list of B dicts, each ``{"class_labels": [N], "boxes": [N,4],
      "unlabelled_classes": [C]}``, boxes in NORMALISED cxcywh (see :func:`boxes_to_hf_target`)

    The image processor optionally normalises annotations for us, but
    its expected input format (COCO-style list of ``{"category_id",
    "bbox"}``) plus its label field name (``labels``) differs subtly
    from what the model consumes on the other side. Doing the box
    conversion ourselves in :func:`boxes_to_hf_target` is smaller
    surface area and easier to test.
    """

    def __init__(self, image_processor) -> None:
        self._processor = image_processor

    def __call__(self, batch: list[dict]) -> dict:
        images = [ex["image"] for ex in batch]
        # Process images only (no annotations arg) — annotations go
        # through our own boxes_to_hf_target to sidestep the
        # coco-format detour.
        pixel = self._processor(images=images, return_tensors="pt")
        labels = [
            boxes_to_hf_target(
                ex["boxes"], ex["width"], ex["height"], ex["unlabelled_classes"]
            )
            for ex in batch
        ]
        return {
            "pixel_values": pixel["pixel_values"],
            "pixel_mask": pixel["pixel_mask"],
            "labels": labels,
        }
