"""Balloon outlines: SAM 2.1 turns each balloon box into a polygon.

Claude is good at saying where a balloon is and poor at tracing it; SAM is the reverse.
"""

from __future__ import annotations

import threading
from collections.abc import Sequence

import numpy as np
from PIL import Image

Polygon = list[list[float]]


def mask_to_polygon(mask: np.ndarray) -> Polygon | None:
    """Outer contour of the largest blob in ``mask``, or ``None`` if there is none.

    Only the outer contour: the lettering inside a balloon would otherwise become holes.
    """
    import cv2

    contours, _ = cv2.findContours(
        mask.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE
    )
    if not contours:
        return None
    outline = cv2.approxPolyDP(max(contours, key=cv2.contourArea), 1.0, True)
    points = outline.reshape(-1, 2)
    if len(points) < 3:
        return None
    return [[float(x), float(y)] for x, y in points]


class BalloonSegmenter:
    """Loads SAM on first use, so the page opens at once and box-only runs skip it."""

    def __init__(self, model_id: str) -> None:
        self._model_id = model_id
        self._loaded = None
        # One GPU, and FastAPI runs sync routes on several threads.
        self._lock = threading.Lock()

    def _load(self):
        if self._loaded is None:
            from transformers import Sam2Model, Sam2Processor

            from svr.detect.device import resolve_device

            device = resolve_device("auto")
            self._loaded = (
                Sam2Processor.from_pretrained(self._model_id),
                Sam2Model.from_pretrained(self._model_id).to(device).eval(),
                device,
            )
        return self._loaded

    def polygons(
        self, image: Image.Image, boxes: Sequence[tuple[float, float, float, float]]
    ) -> list[Polygon | None]:
        """One polygon per box, in page pixels and in the same order."""
        if not boxes:
            return []
        import torch

        with self._lock:
            processor, model, device = self._load()
            inputs = processor(
                images=image.convert("RGB"),
                input_boxes=[[list(box) for box in boxes]],
                return_tensors="pt",
            ).to(device)
            with torch.inference_mode():
                output = model(**inputs, multimask_output=False)
            masks = processor.post_process_masks(
                output.pred_masks.cpu(), inputs["original_sizes"].cpu()
            )[0]
        return [mask_to_polygon(mask[0].numpy()) for mask in masks]
