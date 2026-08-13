"""Model-agnostic detection eval for in-training checkpointing.

Any trainer — magi_v3 today, magi_v4 tomorrow, YOLO-based, whatever —
can call :func:`run_detection_eval` with a per-image ``predict_boxes``
callable to score its current weights against a labelled set. The
caller decides how to produce boxes; this module only knows how to
match them to ground truth and format the numbers for wandb.

Design intent: the trainer keeps its model/processor/device in a
closure. This module never touches torch, transformers, peft, or any
detector-specific import. Adding a new model family doesn't require
touching this file.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PIL import Image

from svr.core.schema import Annotation, Box, load_dir
from svr.eval.collapse import collapse_balloon_like, collapse_text_like
from svr.eval.metrics import evaluate

# One image in → boxes out. Detectors that produce scored boxes should
# populate ``Box.score``; ones that don't (magi_v3 emits tokenized
# output with no per-box confidence) can leave it at 1.0.
PredictBoxesFn = Callable[[Image.Image], list[Box]]

# Well-known page extensions we'll try when a GT filename doesn't match
# an image on disk. Labellers sometimes write ``foo.webp`` into the
# labelme JSON when the raw file is a ``foo.jpg`` (or vice-versa).
_IMAGE_EXT_FALLBACKS: tuple[str, ...] = (".webp", ".jpg", ".jpeg", ".png")


def _resolve_page(pages_dir: Path, image_name: str) -> Path | None:
    """Find the raw page file for a GT annotation, tolerating extension drift."""
    direct = pages_dir / image_name
    if direct.exists():
        return direct
    stem = Path(image_name).stem
    for ext in _IMAGE_EXT_FALLBACKS:
        cand = pages_dir / f"{stem}{ext}"
        if cand.exists():
            return cand
    return None


def run_detection_eval(
    predict_boxes: PredictBoxesFn,
    gt_dir: Path,
    pages_dir: Path,
    *,
    iou_threshold: float = 0.5,
) -> dict[str, float]:
    """Score a detector against ``gt_dir`` under multiple super-class views.

    Returns a flat ``{metric_key: float}`` dict ready to hand directly
    to ``wandb.log``. Two views are reported:

    * ``eval/text_any/{mAP, <cls>/precision, <cls>/recall, <cls>/AP}``
      — all text-carrying classes collapsed into a ``text`` super-class
    * ``eval/balloon_any/{mAP, <cls>/precision, <cls>/recall, <cls>/AP}``
      — balloon-shape sub-classes + magi_v3's ``balloon`` output
      collapsed into a ``balloon`` super-class

    An empty dict signals a data problem (no GT files, or every GT
    image is missing from ``pages_dir``) — the trainer should just
    skip logging in that case.
    """
    gt = load_dir(gt_dir, kind="labelme")
    if not gt:
        return {}

    pred: dict[str, Annotation] = {}
    for image_name in gt:
        img_path = _resolve_page(pages_dir, image_name)
        if img_path is None:
            continue
        image = Image.open(img_path).convert("RGB")
        boxes = predict_boxes(image)
        pred[image_name] = Annotation(
            image=image_name,
            width=image.size[0],
            height=image.size[1],
            boxes=boxes,
        )

    if not pred:
        return {}

    metrics: dict[str, float] = {}
    for view_name, merge_fn, cls_key in [
        ("text_any", collapse_text_like, "text"),
        ("balloon_any", collapse_balloon_like, "balloon"),
    ]:
        gt_v = {k: merge_fn(v) for k, v in gt.items()}
        pred_v = {k: merge_fn(v) for k, v in pred.items()}
        classes = ("panel", cls_key, "character")
        report = evaluate(gt_v, pred_v, iou_threshold=iou_threshold, classes=classes)
        metrics[f"eval/{view_name}/mAP"] = report.map
        for cls in classes:
            m = report.per_class.get(cls)
            if m is None:
                continue
            metrics[f"eval/{view_name}/{cls}/precision"] = m.precision
            metrics[f"eval/{view_name}/{cls}/recall"] = m.recall
            metrics[f"eval/{view_name}/{cls}/AP"] = m.ap
    return metrics
