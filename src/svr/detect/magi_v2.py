"""Magi v2 detector adapter.

Wraps ``ragavsachdeva/magiv2`` and emits predictions in our native JSON
format. Magi v2 outputs four detection classes plus an essential/non-essential
flag on each text box; we map them onto our six-class schema:

    magi panel       -> panel
    magi character   -> character
    magi text (ess.) -> speech_balloon    (best default; narration/thought
                                           are folded in here and will need
                                           a downstream classifier)
    magi text (¬ess.) -> sfx              (SFX + scene text bucket)
    magi tail        -> discarded

Notes:
    * Magi doesn't expose per-box confidences (it internally thresholds),
      so all predictions get score=1.0. That collapses the mAP curve to
      one point but P/R at that point remain meaningful.
    * Some Magi boxes exceed the image bounds by a pixel or two; we clamp
      to the page and drop any that end up degenerate.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import numpy as np
from PIL import Image

from svr.labels.schema import Annotation, Box, CLASSES  # noqa: F401 (schema contract)


# --- Mapping constants ----------------------------------------------------

# Magi output key -> (our class, uses is_essential_text?)
_MAGI_KEYS: tuple[tuple[str, str, bool], ...] = (
    ("panels", "panel", False),
    ("characters", "character", False),
    ("texts", "", True),  # class chosen per-item from is_essential_text
)


def _load_model(device: str):
    # Imports live inside the function so the rest of svr can be imported
    # in environments where torch/transformers aren't installed.
    import torch
    from transformers import AutoModel

    if device == "auto":
        if torch.cuda.is_available():
            device = "cuda"
        elif torch.backends.mps.is_available():
            device = "mps"
        else:
            device = "cpu"
    model = AutoModel.from_pretrained(
        "ragavsachdeva/magiv2", trust_remote_code=True
    ).to(device).eval()
    return model, device


def _clamp_box(
    xyxy: tuple[float, float, float, float], w: int, h: int
) -> tuple[float, float, float, float] | None:
    x1, y1, x2, y2 = xyxy
    x1 = max(0.0, min(float(x1), float(w)))
    y1 = max(0.0, min(float(y1), float(h)))
    x2 = max(0.0, min(float(x2), float(w)))
    y2 = max(0.0, min(float(y2), float(h)))
    if x2 - x1 < 1.0 or y2 - y1 < 1.0:
        return None
    return (x1, y1, x2, y2)


def _to_annotation(
    image_name: str, size: tuple[int, int], magi_result: dict
) -> Annotation:
    w, h = size
    boxes: list[Box] = []
    for magi_key, target_cls, uses_essential in _MAGI_KEYS:
        raw_boxes = magi_result.get(magi_key, [])
        essential_flags = magi_result.get("is_essential_text", [])
        for i, xyxy in enumerate(raw_boxes):
            clamped = _clamp_box(tuple(xyxy), w, h)
            if clamped is None:
                continue
            if uses_essential:
                is_essential = bool(essential_flags[i]) if i < len(essential_flags) else True
                cls = "speech_balloon" if is_essential else "sfx"
            else:
                cls = target_cls
            boxes.append(Box(cls=cls, xyxy=clamped, score=1.0))
    return Annotation(image=image_name, width=w, height=h, boxes=boxes)


@dataclass
class MagiV2Predictor:
    device: str = "auto"

    def __post_init__(self) -> None:
        self._model = None
        self._device = None

    def _ensure_loaded(self) -> None:
        if self._model is None:
            self._model, self._device = _load_model(self.device)

    def predict_pages(self, pages: Iterable[Path]) -> list[Annotation]:
        """Run Magi v2 on the given page image files, return one Annotation each.

        Order of ``pages`` is preserved (Magi is run as a single chapter
        batch so its chapter-wide association bookkeeping stays valid, even
        though we throw those associations away).
        """
        import torch

        self._ensure_loaded()
        page_list = list(pages)
        if not page_list:
            return []

        images_np: list[np.ndarray] = []
        sizes: list[tuple[int, int]] = []
        for p in page_list:
            img = Image.open(p).convert("L").convert("RGB")
            sizes.append(img.size)  # (w, h)
            images_np.append(np.array(img))

        with torch.no_grad():
            results = self._model.do_chapter_wide_prediction(
                images_np,
                {"images": [], "names": []},
                use_tqdm=False,
                do_ocr=False,
            )

        anns: list[Annotation] = []
        for p, size, r in zip(page_list, sizes, results, strict=True):
            anns.append(_to_annotation(p.name, size, r))
        return anns


def annotation_to_json(ann: Annotation) -> dict:
    return {
        "image": ann.image,
        "width": ann.width,
        "height": ann.height,
        "flags": sorted(ann.flags),
        "boxes": [
            {"cls": b.cls, "xyxy": list(b.xyxy), "score": b.score} for b in ann.boxes
        ],
    }


def write_predictions(anns: Iterable[Annotation], out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for ann in anns:
        stem = Path(ann.image).stem
        dest = out_dir / f"{stem}.json"
        dest.write_text(json.dumps(annotation_to_json(ann), indent=2))
        paths.append(dest)
    return paths
