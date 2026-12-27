"""Reading-order utilities.

Manga is read **right-to-left, top-to-bottom**: from the top-right panel,
across to the left, then down to the next row. Within a panel, dialogue
generally reads the same way, though we use a simpler top-to-bottom sort
which handles the common cases and errs conservatively.

The functions that matter here:

    order_panels(panels)                       -> list ordered R->L, T->B
    order_page_panels(panels, width, height)   -> same, right page of a double
                                                  page before the left one
    assign_texts_to_panels(panels, texts)      -> list[list[Box]] per panel,
                                                  each already in reading order

Both panel ordering and text ordering use **recursive X-Y cut** (aka
recursive projection profile), but with different priorities:

* Panels prefer horizontal cuts (rows of panels first), falling back
  to vertical and finally to a soft center-gap cut.
* Text within a panel prefers whichever cut has the larger normalized
  gap — manga reads R-to-L, and short-form dialogue balloons often
  cluster into columns even when they also happen to line up as rows.
  A 2x2 grid gets read column-first; a widely-spaced row-of-balloons
  gets read row-first (the horizontal gap wins).

Both fall back to sorting by ``(-x2, y1)`` — right-edge-first, then
top-edge — when no cut is separable.
"""

from __future__ import annotations

from svr.core.double_page import crosses_middle, is_double_page
from svr.core.schema import Box

# Allowed overlap (in pixels) between two panel edges before we still
# consider them cleanly separable. Absorbs detection jitter where
# neighbouring panel bboxes cross by a handful of pixels. 15 is small
# relative to typical panels (>100 px) but wide enough to survive the
# noise we see in Magi outputs.
_CUT_TOLERANCE = 15.0

# Row-first prior applied at the soft-cut fallback. The strict
# edge-based cut already encodes this by trying horizontal before
# vertical — the soft cut needs the same nudge or a page with a
# many-narrow-panel layout can score its vertical center gap higher
# than a real horizontal row split (regression: chapter 1 page 12).
# 1.5 was chosen to fix page 12 without regressing page 30's tall-right
# split (see test_big_panel_overlapping_left_column_still_reads_top_to_bottom).
_HORIZONTAL_SOFT_BIAS = 1.5


def _find_horizontal_cut(panels: list[Box]) -> float | None:
    """Return a y-coordinate splitting panels into a top and bottom group,
    or None if no such gap exists. Panels may overlap by up to
    ``_CUT_TOLERANCE`` pixels and still be considered separable."""
    if len(panels) < 2:
        return None
    ordered = sorted(panels, key=lambda p: p.xyxy[1])
    max_bottom = ordered[0].xyxy[3]
    for p in ordered[1:]:
        top = p.xyxy[1]
        if top >= max_bottom - _CUT_TOLERANCE:
            return (max_bottom + top) / 2
        if p.xyxy[3] > max_bottom:
            max_bottom = p.xyxy[3]
    return None


def _find_vertical_cut(panels: list[Box]) -> float | None:
    if len(panels) < 2:
        return None
    ordered = sorted(panels, key=lambda p: p.xyxy[0])
    max_right = ordered[0].xyxy[2]
    for p in ordered[1:]:
        left = p.xyxy[0]
        if left >= max_right - _CUT_TOLERANCE:
            return (max_right + left) / 2
        if p.xyxy[2] > max_right:
            max_right = p.xyxy[2]
    return None


def _cy(p: Box) -> float:
    return (p.xyxy[1] + p.xyxy[3]) / 2


def _cx(p: Box) -> float:
    return (p.xyxy[0] + p.xyxy[2]) / 2


def _find_center_gap_cut(
    panels: list[Box], horizontal_bias: float = 1.0
) -> tuple[str, float] | None:
    """Locate the biggest gap between panel *centers* on either axis.

    Returns ``("horizontal", y)`` or ``("vertical", x)``, whichever axis
    shows the larger gap scored against the median panel dimension in
    that axis. Used as a soft fallback when strict edge-based cuts fail.

    Scoring by median (not by axis span) matters for 2-panel groups: with
    only one gap, the span-relative score is always 1.0 on both axes, so
    a 1-pixel y-gap ties a 256-pixel x-gap and picks arbitrarily. Median
    normalization asks "is this gap large compared to a typical panel in
    this axis?", which correctly picks the vertical split.

    ``horizontal_bias`` multiplies the horizontal score. Panel ordering
    passes ``_HORIZONTAL_SOFT_BIAS`` to encode manga's row-first
    convention; text-within-panel ordering uses the default 1.0 because
    dialogue balloons often cluster into columns even when they also
    happen to line up as rows.
    """
    if len(panels) < 2:
        return None
    widths = sorted(p.xyxy[2] - p.xyxy[0] for p in panels)
    heights = sorted(p.xyxy[3] - p.xyxy[1] for p in panels)
    median_w = widths[len(widths) // 2]
    median_h = heights[len(heights) // 2]
    best: tuple[float, str, float] | None = None
    for axis, get_center, median_dim, bias in (
        ("horizontal", _cy, median_h, horizontal_bias),
        ("vertical", _cx, median_w, 1.0),
    ):
        if median_dim <= 0:
            continue
        centers = sorted(get_center(p) for p in panels)
        max_gap = 0.0
        cut_pos: float | None = None
        for i in range(1, len(centers)):
            gap = centers[i] - centers[i - 1]
            if gap > max_gap:
                max_gap = gap
                cut_pos = (centers[i - 1] + centers[i]) / 2
        if cut_pos is None:
            continue
        score = (max_gap / median_dim) * bias
        if best is None or score > best[0]:
            best = (score, axis, cut_pos)
    if best is None:
        return None
    return best[1], best[2]


def _recursive_cut(panels: list[Box]) -> list[Box]:
    if len(panels) <= 1:
        return list(panels)
    cut = _find_horizontal_cut(panels)
    if cut is not None:
        top = [p for p in panels if _cy(p) < cut]
        bot = [p for p in panels if _cy(p) >= cut]
        if top and bot:
            return _recursive_cut(top) + _recursive_cut(bot)
    cut = _find_vertical_cut(panels)
    if cut is not None:
        right = [p for p in panels if _cx(p) >= cut]
        left = [p for p in panels if _cx(p) < cut]
        if right and left:
            return _recursive_cut(right) + _recursive_cut(left)
    # Strict edge-based cuts failed. Try a soft cut on panel centers — this
    # rescues layouts where a big panel's bbox overlaps neighbours but the
    # centers still cluster clearly into columns or rows. Bias horizontal
    # to match the row-first prior the strict cut already applies.
    soft = _find_center_gap_cut(panels, horizontal_bias=_HORIZONTAL_SOFT_BIAS)
    if soft is not None:
        axis, cut = soft
        if axis == "horizontal":
            top = [p for p in panels if _cy(p) < cut]
            bot = [p for p in panels if _cy(p) >= cut]
            if top and bot:
                return _recursive_cut(top) + _recursive_cut(bot)
        else:
            right = [p for p in panels if _cx(p) >= cut]
            left = [p for p in panels if _cx(p) < cut]
            if right and left:
                return _recursive_cut(right) + _recursive_cut(left)
    return sorted(panels, key=lambda p: (-p.xyxy[2], p.xyxy[1]))


def order_panels(panels: list[Box]) -> list[Box]:
    """Return panels in manga reading order (right-to-left, top-to-bottom)."""
    return _recursive_cut(list(panels))


def order_page_panels(panels: list[Box], width: int, height: int) -> list[Box]:
    """Like :func:`order_panels`, but a double page is read one page at a time.

    Rows usually line up across the fold, so cutting the whole image into rows would
    jump to the left page before the right one is finished.
    """
    if not is_double_page(width, height) or crosses_middle(panels, width):
        return order_panels(panels)
    right = [p for p in panels if _cx(p) >= width / 2]
    left = [p for p in panels if _cx(p) < width / 2]
    return order_panels(right) + order_panels(left)


def _order_texts(boxes: list[Box]) -> list[Box]:
    """Order text bubbles within a single panel.

    Text-within-panel differs from panel layout: manga reads
    right-to-left first, so when a column boundary and a row boundary
    both exist, we prefer the split whose gap is *larger* (normalized
    by the median box size on that axis). This picks column-first when
    columns are more clearly separated and row-first when rows are.

    Panel ordering, by contrast, hard-prefers rows because manga pages
    are laid out as rows of panels. See :func:`_recursive_cut`.
    """
    if len(boxes) <= 1:
        return list(boxes)

    soft = _find_center_gap_cut(boxes)
    if soft is not None:
        axis, cut = soft
        if axis == "horizontal":
            top = [t for t in boxes if _cy(t) < cut]
            bot = [t for t in boxes if _cy(t) >= cut]
            if top and bot:
                return _order_texts(top) + _order_texts(bot)
        else:
            right = [t for t in boxes if _cx(t) >= cut]
            left = [t for t in boxes if _cx(t) < cut]
            if right and left:
                return _order_texts(right) + _order_texts(left)

    return sorted(boxes, key=lambda b: (-b.xyxy[2], b.xyxy[1]))


def _center(box: Box) -> tuple[float, float]:
    x1, y1, x2, y2 = box.xyxy
    return ((x1 + x2) / 2, (y1 + y2) / 2)


def _area(xyxy: tuple[float, float, float, float]) -> float:
    x1, y1, x2, y2 = xyxy
    return max(0.0, x2 - x1) * max(0.0, y2 - y1)


def _intersection_area(
    a: tuple[float, float, float, float], b: tuple[float, float, float, float]
) -> float:
    ax1, ay1, ax2, ay2 = a
    bx1, by1, bx2, by2 = b
    iw = max(0.0, min(ax2, bx2) - max(ax1, bx1))
    ih = max(0.0, min(ay2, by2) - max(ay1, by1))
    return iw * ih


def assign_texts_to_panels(
    panels: list[Box], texts: list[Box], containment_threshold: float = 0.5
) -> list[list[Box]]:
    """For each panel (in the given order), return its text boxes in reading order.

    Thin wrapper around :func:`assign_texts_with_bridges` that drops the
    bridge metadata — kept for callers that only need panel buckets.
    """
    with_bridges = assign_texts_with_bridges(panels, texts, containment_threshold)
    return [[box for box, _ in bucket] for bucket in with_bridges]


def assign_texts_with_bridges(
    panels: list[Box],
    texts: list[Box],
    containment_threshold: float = 0.5,
    bridge_threshold: float = 0.2,
    bridge_pad: float = 15.0,
) -> list[list[tuple[Box, int | None]]]:
    """Like :func:`assign_texts_to_panels`, but each entry is ``(box, bridge_to)``.

    ``bridge_to`` is the index of a second panel the box overlaps by at
    least ``bridge_threshold`` of its own area — the non-primary panel
    with the highest containment. ``None`` for ordinary single-panel
    bubbles.

    A text box is assigned to its **primary** panel — the one containing
    the largest fraction of it — as long as that fraction is at least
    ``containment_threshold``. Bridge annotation is additive: the bubble
    still appears once, in its primary panel's bucket, with the sibling
    panel index recorded so the reader can pause on it during the
    transition.

    ``bridge_pad`` (pixels) rescues bubbles that visually span two panels
    but were detected tight to the text: if the raw bubble has zero
    overlap with a sibling panel but ends within ``bridge_pad`` pixels of
    its edge, we retry containment with the padded bbox. The pad is only
    applied when the bubble *already extends at least a little outside*
    its primary panel — otherwise a bubble tucked into a corner of its
    primary would falsely bridge to whatever panel sat 15 pixels away.
    """
    # Bubble must be at least this fraction outside its primary panel
    # before the padded fallback is allowed to fire.
    padded_outside_min = 0.05
    primary_of: list[int] = []
    bridge_of: list[int | None] = []
    valid_texts: list[Box] = []
    for t in texts:
        t_area = _area(t.xyxy)
        if t_area <= 0:
            continue
        fracs = [_intersection_area(t.xyxy, p.xyxy) / t_area for p in panels]
        if not fracs:
            continue
        best_i = max(range(len(fracs)), key=lambda i: fracs[i])
        if fracs[best_i] < containment_threshold:
            continue
        allow_padded = fracs[best_i] < 1.0 - padded_outside_min
        padded = (
            t.xyxy[0] - bridge_pad,
            t.xyxy[1] - bridge_pad,
            t.xyxy[2] + bridge_pad,
            t.xyxy[3] + bridge_pad,
        )
        bridge_i: int | None = None
        bridge_frac = 0.0
        for i, f in enumerate(fracs):
            if i == best_i:
                continue
            if f == 0.0 and allow_padded:
                f = _intersection_area(padded, panels[i].xyxy) / t_area
            if f >= bridge_threshold and f > bridge_frac:
                bridge_frac = f
                bridge_i = i
        primary_of.append(best_i)
        bridge_of.append(bridge_i)
        valid_texts.append(t)

    buckets: list[list[tuple[Box, int | None]]] = [[] for _ in panels]
    for t, pi, bi in zip(valid_texts, primary_of, bridge_of, strict=True):
        buckets[pi].append((t, bi))

    ordered_buckets: list[list[tuple[Box, int | None]]] = []
    for bucket in buckets:
        boxes = [b for b, _ in bucket]
        meta = {id(b): bi for b, bi in bucket}
        ordered = [(b, meta[id(b)]) for b in _order_texts(boxes)]
        ordered_buckets.append(ordered)
    return ordered_buckets
