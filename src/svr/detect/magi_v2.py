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

from collections.abc import Callable, Iterable
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image

from svr.core.schema import CLASSES, Annotation, Box  # noqa: F401 (schema contract)
from svr.detect.device import resolve_device
from svr.detect.postprocess import (
    nms_per_class,
    refine_text_boxes,
    suppress_contained_boxes,
)

# --- Mapping constants ----------------------------------------------------

# Magi output key -> (our class, uses is_essential_text?)
_MAGI_KEYS: tuple[tuple[str, str, bool], ...] = (
    ("panels", "panel", False),
    ("characters", "character", False),
    ("texts", "", True),  # class chosen per-item from is_essential_text
)


@contextmanager
def _magiv2_load_patches():
    """Apply load settings Magi v2 doesn't expose but upstream libraries recommend.

    * ``use_pretrained_backbone=False`` — Magi's checkpoint already includes the
      detection ResNet weights. Preloading ImageNet weights during init is
      redundant and fails noisily because transformers builds submodules on the
      meta device (the source of the ``assign=True`` warnings).
    * ``use_fast=False`` on TrOCR — the saved processor is slow; setting this
      explicitly silences the transformers advisory without changing behaviour.
    """
    from transformers import TrOCRProcessor

    orig_from_pretrained = TrOCRProcessor.from_pretrained.__func__

    @classmethod
    def trocr_from_pretrained(cls, pretrained_model_name_or_path, *args, **kwargs):
        kwargs.setdefault("use_fast", False)
        return orig_from_pretrained(cls, pretrained_model_name_or_path, *args, **kwargs)

    TrOCRProcessor.from_pretrained = trocr_from_pretrained
    try:
        yield
    finally:
        TrOCRProcessor.from_pretrained = classmethod(orig_from_pretrained)


def _load_model(device: str):
    # Imports live inside the function so the rest of svr can be imported
    # in environments where torch/transformers aren't installed.
    from transformers import AutoConfig, AutoModel

    resolved = resolve_device(device)

    config = AutoConfig.from_pretrained("ragavsachdeva/magiv2", trust_remote_code=True)
    config.detection_model_config.use_pretrained_backbone = False

    with _magiv2_load_patches():
        model = AutoModel.from_pretrained(
            "ragavsachdeva/magiv2", trust_remote_code=True, config=config
        ).to(resolved).eval()
    return model, resolved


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


def _rescale_annotation(
    ann: Annotation, target_size: tuple[int, int]
) -> Annotation:
    """Rescale an annotation's boxes and dims to a new image size."""
    tw, th = target_size
    sx = tw / ann.width
    sy = th / ann.height
    rescaled = [
        Box(
            cls=b.cls,
            xyxy=(b.xyxy[0] * sx, b.xyxy[1] * sy, b.xyxy[2] * sx, b.xyxy[3] * sy),
            score=b.score,
        )
        for b in ann.boxes
    ]
    return Annotation(image=ann.image, width=tw, height=th, boxes=rescaled, flags=ann.flags)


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
    # Postprocess knobs. None / False = disabled for a fair "raw Magi" baseline.
    character_nms_iou: float | None = None
    text_nms_iou: float | None = None
    text_containment_suppression: float | None = None
    expand_balloons: bool = False
    reclassify_balloons: bool = False
    upsample: float = 1.0
    _model: object = field(default=None, init=False, repr=False)
    _device: str | None = field(default=None, init=False, repr=False)

    def _ensure_loaded(self) -> None:
        if self._model is None:
            self._model, self._device = _load_model(self.device)

    def predict_pages(
        self,
        pages: Iterable[Path],
        *,
        on_progress: Callable[[int, int], None] | None = None,
    ) -> list[Annotation]:
        """Run Magi v2 on the given page image files, return one Annotation each.

        Order of ``pages`` is preserved (Magi is run as a single chapter
        batch so its chapter-wide association bookkeeping stays valid, even
        though we throw those associations away).

        That batching is why ``on_progress`` fires only once, at
        completion: there is no per-page boundary to report from without
        breaking the chapter-wide association pass. Callers relying on
        progress for liveness should prefer a per-page detector.
        """
        import torch

        self._ensure_loaded()
        page_list = list(pages)
        if not page_list:
            return []
        total = len(page_list)

        images_rgb: list[np.ndarray] = []
        images_gray: list[np.ndarray] = []
        orig_sizes: list[tuple[int, int]] = []
        det_sizes: list[tuple[int, int]] = []
        for p in page_list:
            pil_gray = Image.open(p).convert("L")
            pil_rgb = pil_gray.convert("RGB")
            orig_sizes.append(pil_gray.size)  # (w, h)
            if self.upsample != 1.0:
                w0, h0 = pil_gray.size
                new_size = (int(round(w0 * self.upsample)), int(round(h0 * self.upsample)))
                pil_rgb = pil_rgb.resize(new_size, Image.LANCZOS)
                pil_gray = pil_gray.resize(new_size, Image.LANCZOS)
            det_sizes.append(pil_gray.size)
            images_rgb.append(np.array(pil_rgb))
            images_gray.append(np.array(pil_gray))

        with torch.no_grad():
            results = self._model.do_chapter_wide_prediction(
                images_rgb,
                {"images": [], "names": []},
                use_tqdm=False,
                do_ocr=False,
            )

        anns: list[Annotation] = []
        for p, orig_size, det_size, gray, r in zip(
            page_list, orig_sizes, det_sizes, images_gray, results, strict=True
        ):
            ann = _to_annotation(p.name, det_size, r)
            ann.boxes = self._postprocess(ann.boxes, gray)
            if det_size != orig_size:
                ann = _rescale_annotation(ann, orig_size)
            anns.append(ann)
        if on_progress is not None:
            # Chapter-batched, so this is the first and only boundary.
            on_progress(total, total)
        return anns

    def _postprocess(self, boxes: list[Box], gray: np.ndarray) -> list[Box]:
        if self.expand_balloons:
            boxes = refine_text_boxes(gray, boxes, classify=self.reclassify_balloons)
        if self.character_nms_iou is not None:
            char = nms_per_class(
                [b for b in boxes if b.cls == "character"], self.character_nms_iou
            )
            boxes = [b for b in boxes if b.cls != "character"] + char
        if self.text_nms_iou is not None:
            from svr.core.schema import TEXT_CLASSES

            text = nms_per_class(
                [b for b in boxes if b.cls in TEXT_CLASSES], self.text_nms_iou
            )
            boxes = [b for b in boxes if b.cls not in TEXT_CLASSES] + text
        if self.text_containment_suppression is not None:
            from svr.core.schema import TEXT_CLASSES

            text = suppress_contained_boxes(
                [b for b in boxes if b.cls in TEXT_CLASSES],
                self.text_containment_suppression,
            )
            boxes = [b for b in boxes if b.cls not in TEXT_CLASSES] + text
        return boxes


