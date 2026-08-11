"""Post-processing helpers for detector outputs.

Three independent pieces of logic:

    nms_per_class            greedy per-class NMS on Box lists
    expand_text_to_balloon   given a text seed box + a grayscale page,
                             flood-expand to the enclosing balloon region
                             via connected components on an Otsu-binarized
                             crop; falls back to the seed if nothing sensible
                             is found
    classify_balloon_shape   maps a binary balloon mask onto
                             {narration_box, thought_balloon, speech_balloon}
                             from rectangularity + convexity

Kept pure (numpy in, numpy out) so they're testable without I/O.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import replace

import numpy as np
from scipy import ndimage
from scipy.spatial import ConvexHull, QhullError

from svr.eval.metrics import iou
from svr.labels.schema import Box

# --- NMS ------------------------------------------------------------------


def nms_per_class(boxes: list[Box], iou_threshold: float) -> list[Box]:
    """Greedy per-class NMS. Keeps the highest-score box in each cluster."""
    if iou_threshold >= 1.0:
        return list(boxes)
    by_class: dict[str, list[Box]] = defaultdict(list)
    for b in boxes:
        by_class[b.cls].append(b)
    kept: list[Box] = []
    for cls_boxes in by_class.values():
        cls_boxes.sort(key=lambda b: -b.score)
        cls_kept: list[Box] = []
        for b in cls_boxes:
            if all(iou(b.xyxy, k.xyxy) < iou_threshold for k in cls_kept):
                cls_kept.append(b)
        kept.extend(cls_kept)
    return kept


def _box_area(xyxy: tuple[float, float, float, float]) -> float:
    x1, y1, x2, y2 = xyxy
    return max(0.0, x2 - x1) * max(0.0, y2 - y1)


def _box_intersection(
    a: tuple[float, float, float, float], b: tuple[float, float, float, float]
) -> float:
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    iw = max(0.0, min(ax2, bx2) - max(ax1, bx1))
    ih = max(0.0, min(ay2, by2) - max(ay1, by1))
    return iw * ih


def suppress_text_inside_balloon(
    boxes: list[Box],
    *,
    containment_threshold: float = 0.8,
    text_cls: str = "text",
    balloon_cls: str = "balloon",
) -> list[Box]:
    """Drop text boxes whose area is mostly contained inside a balloon.

    **This is a compatibility op for single-labeled ground truth.**
    Leave it OFF (``containment_threshold=0.0``) when GT dual-labels
    every bubble with both the balloon shape AND the tight text bbox —
    which is the current MHA convention. Turning it on then destroys
    legitimate ``text`` detections the model was trained to emit and
    tanks recall on the ``text`` class.

    When it IS useful: legacy datasets where GT only labels the balloon
    region. There, magi_v3's dual output looks like a duplicate — each
    bubble matches both the balloon and the text pred against the
    single GT box, and the extra prediction becomes an FP. This op
    kills the ``text`` inside a ``balloon`` so only the balloon
    survives, restoring precision at the cost of losing the tight-text
    signal (which the GT doesn't score anyway).

    Rule: for each ``text`` box, if at least ``containment_threshold``
    of its area lies inside any ``balloon`` box, drop the text.
    Floating text (chapter titles, captions outside every bubble) is
    preserved. Class-scoped — never touches sfx / character / face /
    panel.
    """
    balloons = [b for b in boxes if b.cls == balloon_cls]
    if not balloons or containment_threshold <= 0.0:
        return list(boxes)
    kept: list[Box] = []
    for b in boxes:
        if b.cls != text_cls:
            kept.append(b)
            continue
        area = _box_area(b.xyxy)
        if area <= 0:
            continue
        contained = False
        for ball in balloons:
            if _box_intersection(b.xyxy, ball.xyxy) / area >= containment_threshold:
                contained = True
                break
        if not contained:
            kept.append(b)
    return kept


def suppress_contained_boxes(
    boxes: list[Box], containment_threshold: float = 0.8
) -> list[Box]:
    """Nested-duplicate suppression: drop the smaller when it lies mostly
    inside a larger box.

    Rule: for each pair (S, L) with area(S) <= area(L), if
    ``intersection(S, L) / area(S) >= containment_threshold`` we drop S.

    Rationale: the larger box may cover additional legitimate content
    beyond S (e.g., a second bubble that Magi merged into a single
    detection), so dropping L would create a coverage hole. The smaller
    nested box is safe to drop because L already covers its region.

    Not class-partitioned — a ``thought_balloon`` swallowing a nested
    ``speech_balloon`` triggers the rule too. Callers that want per-class
    behavior should pre-filter.
    """
    ordered = sorted(boxes, key=lambda b: _box_area(b.xyxy))
    dropped: set[int] = set()
    for i, small in enumerate(ordered):
        if i in dropped:
            continue
        small_area = _box_area(small.xyxy)
        if small_area <= 0:
            dropped.add(i)
            continue
        for j in range(i + 1, len(ordered)):
            if j in dropped:
                continue
            inter = _box_intersection(small.xyxy, ordered[j].xyxy)
            if inter / small_area >= containment_threshold:
                dropped.add(i)
                break
    return [b for k, b in enumerate(ordered) if k not in dropped]


# --- Balloon expansion ----------------------------------------------------


def _clip_int(v: float, lo: int, hi: int) -> int:
    return max(lo, min(int(round(v)), hi))


def expand_text_to_balloon(
    gray: np.ndarray,
    xyxy: tuple[float, float, float, float],
    *,
    pad_ratio: float = 1.5,
    color_tolerance: int = 60,
    max_expansion: float = 8.0,
) -> tuple[tuple[float, float, float, float], np.ndarray] | None:
    """Expand a text seed box to the enclosing balloon.

    Algorithm:
        1. Crop a padded region around the seed.
        2. Estimate the balloon fill color as the *median* of the seed
           interior pixels (robust against text ink strokes inside it).
        3. Binarize the crop by "close to that fill color" within
           ``color_tolerance``.
        4. Fill small holes so text ink doesn't fragment the balloon.
        5. Label connected components; pick the one dominating the seed.
        6. Take that component's bbox in absolute coordinates.

    Returns:
        (expanded_xyxy, balloon_mask_relative_to_expanded_box) on success,
        None if the component is missing, degenerate, or larger than
        ``max_expansion`` times the seed area (looks like page-scale bg,
        not a balloon).
    """
    H, W = gray.shape[:2]
    x1, y1, x2, y2 = xyxy
    sw, sh = x2 - x1, y2 - y1
    if sw < 2 or sh < 2:
        return None

    px = sw * pad_ratio
    py = sh * pad_ratio
    cx1 = _clip_int(x1 - px, 0, W - 1)
    cy1 = _clip_int(y1 - py, 0, H - 1)
    cx2 = _clip_int(x2 + px, cx1 + 1, W)
    cy2 = _clip_int(y2 + py, cy1 + 1, H)
    crop = gray[cy1:cy2, cx1:cx2]
    if crop.size == 0:
        return None

    ix1 = _clip_int(x1 - cx1, 0, crop.shape[1] - 1)
    iy1 = _clip_int(y1 - cy1, 0, crop.shape[0] - 1)
    ix2 = _clip_int(x2 - cx1, ix1 + 1, crop.shape[1])
    iy2 = _clip_int(y2 - cy1, iy1 + 1, crop.shape[0])
    seed_patch = crop[iy1:iy2, ix1:ix2]
    if seed_patch.size == 0:
        return None

    fill_color = int(np.median(seed_patch))
    diff = np.abs(crop.astype(np.int16) - fill_color)
    binary = diff <= color_tolerance
    binary = ndimage.binary_fill_holes(binary)

    labels, _ = ndimage.label(binary)
    seed_labels = labels[iy1:iy2, ix1:ix2]
    seed_labels = seed_labels[seed_labels > 0]
    if seed_labels.size == 0:
        return None
    values, counts = np.unique(seed_labels, return_counts=True)
    dominant = int(values[int(np.argmax(counts))])

    mask = labels == dominant
    ys, xs = np.where(mask)
    if xs.size == 0:
        return None

    seed_area = sw * sh
    if mask.sum() > max_expansion * seed_area:
        return None

    ex1 = int(xs.min()) + cx1
    ey1 = int(ys.min()) + cy1
    ex2 = int(xs.max()) + 1 + cx1
    ey2 = int(ys.max()) + 1 + cy1
    return (float(ex1), float(ey1), float(ex2), float(ey2)), mask


# --- Balloon shape classification -----------------------------------------


def classify_balloon_shape(
    mask: np.ndarray,
    *,
    rectangularity_threshold: float = 0.92,
    convexity_threshold: float = 0.75,
) -> str:
    """Map a binary balloon-interior mask to a text-container class.

    Rules (in order):
        rectangularity > rectangularity_threshold  -> narration_box
        convexity      < convexity_threshold       -> thought_balloon
        else                                       -> speech_balloon

    rectangularity = filled_area / bbox_area           (1.0 for axis-aligned rect)
    convexity      = filled_area / convex_hull_area    (1.0 for convex blob)
    """
    ys, xs = np.where(mask)
    if xs.size == 0:
        return "speech_balloon"
    filled = float(mask.sum())
    bbox_area = float((xs.max() - xs.min() + 1) * (ys.max() - ys.min() + 1))
    rectangularity = filled / bbox_area if bbox_area > 0 else 0.0
    if rectangularity >= rectangularity_threshold:
        return "narration_box"

    pts = np.column_stack([xs, ys])
    if pts.shape[0] >= 3:
        try:
            hull = ConvexHull(pts)
            hull_area = float(hull.volume)  # in 2D, .volume is area
            convexity = filled / hull_area if hull_area > 0 else 1.0
        except QhullError:
            convexity = 1.0
    else:
        convexity = 1.0
    if convexity < convexity_threshold:
        return "thought_balloon"
    return "speech_balloon"


# --- End-to-end helper ----------------------------------------------------


def refine_text_boxes(
    gray: np.ndarray,
    boxes: list[Box],
    *,
    classify: bool = True,
) -> list[Box]:
    """For each text-class Box, expand to the enclosing balloon and (optionally)
    reclassify to narration/thought/speech. SFX boxes are left alone (SFX is
    not typically inside a balloon)."""
    out: list[Box] = []
    for b in boxes:
        if b.cls not in {"speech_balloon", "thought_balloon", "narration_box"}:
            out.append(b)
            continue
        result = expand_text_to_balloon(gray, b.xyxy)
        if result is None:
            out.append(b)
            continue
        new_xyxy, mask = result
        new_cls = classify_balloon_shape(mask) if classify else b.cls
        out.append(replace(b, xyxy=new_xyxy, cls=new_cls))
    return out
