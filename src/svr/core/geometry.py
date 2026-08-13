"""Axis-aligned box geometry helpers.

Kept dependency-free (no numpy, no torch) so postprocess, eval, and
reader-order code can all share the same primitive without pulling in
heavy imports.
"""

from __future__ import annotations


def iou(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> float:
    """Intersection-over-union of two xyxy boxes."""
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = max(0.0, ix2 - ix1), max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter == 0.0:
        return 0.0
    area_a = (ax2 - ax1) * (ay2 - ay1)
    area_b = (bx2 - bx1) * (by2 - by1)
    return inter / (area_a + area_b - inter)


def containment(
    inner: tuple[float, float, float, float], outer: tuple[float, float, float, float]
) -> float:
    """Fraction of ``inner``'s area that falls inside ``outer``.

    Asymmetric, unlike :func:`iou`: a tiny box fully inside a huge one
    scores 1.0. Used to decide nesting (is this text *in* that balloon?)
    where relative size is irrelevant.
    """
    ix1, iy1 = max(inner[0], outer[0]), max(inner[1], outer[1])
    ix2, iy2 = min(inner[2], outer[2]), min(inner[3], outer[3])
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    if inter == 0.0:
        return 0.0
    area_inner = (inner[2] - inner[0]) * (inner[3] - inner[1])
    if area_inner <= 0.0:
        return 0.0
    return inter / area_inner
