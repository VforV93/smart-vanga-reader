"""Reading-order utilities.

Manga is read **right-to-left, top-to-bottom**: from the top-right panel,
across to the left, then down to the next row. Within a panel, dialogue
generally reads the same way, though we use a simpler top-to-bottom sort
which handles the common cases and errs conservatively.

Two functions live here:

    order_panels(panels)                       -> list ordered R->L, T->B
    assign_texts_to_panels(panels, texts)      -> list[list[Box]] per panel,
                                                  each already in reading order

Panel ordering uses a **recursive X-Y cut** (aka recursive projection
profile). At each step we look for a horizontal gap that cleanly splits
the panels into top vs bottom groups (top first), or, failing that, a
vertical gap that splits into right vs left (right first). We recurse
into each side. This naturally handles the tall-panel case where a
right-column panel spans multiple rows on the left — a naive row-grouping
heuristic lumps everything into one row and interleaves wrong.

Text ordering keeps the simpler row-group approach: dialogue boxes are
small enough that the pathological tall-neighbour case doesn't arise, and
the tolerance is looser to accommodate hand-drawn balloons.
"""

from __future__ import annotations

from svr.labels.schema import Box

# Allowed overlap (in pixels) between two panel edges before we still
# consider them cleanly separable. Absorbs detection jitter where
# neighbouring panel bboxes cross by a handful of pixels. 15 is small
# relative to typical panels (>100 px) but wide enough to survive the
# noise we see in Magi outputs.
_CUT_TOLERANCE = 15.0


def _row_group(panels: list[Box], row_tolerance_frac: float = 0.5) -> list[list[Box]]:
    """Bucket boxes into rows by vertical overlap.

    Two boxes belong to the same row if the vertical overlap between them
    exceeds ``row_tolerance_frac`` of the shorter box's height.
    """
    remaining = sorted(panels, key=lambda b: b.xyxy[1])
    rows: list[list[Box]] = []
    for p in remaining:
        py1, py2 = p.xyxy[1], p.xyxy[3]
        ph = py2 - py1
        placed = False
        for row in rows:
            for q in row:
                qy1, qy2 = q.xyxy[1], q.xyxy[3]
                qh = qy2 - qy1
                overlap = min(py2, qy2) - max(py1, qy1)
                if overlap >= row_tolerance_frac * min(ph, qh):
                    row.append(p)
                    placed = True
                    break
            if placed:
                break
        if not placed:
            rows.append([p])
    rows.sort(key=lambda r: min(b.xyxy[1] for b in r))
    return rows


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


def _find_center_gap_cut(panels: list[Box]) -> tuple[str, float] | None:
    """Locate the biggest gap between panel *centers* on either axis.

    Returns ``("horizontal", y)`` or ``("vertical", x)``, whichever axis
    shows the larger gap scored against the median panel dimension in
    that axis. Used as a soft fallback when strict edge-based cuts fail.

    Scoring by median (not by axis span) matters for 2-panel groups: with
    only one gap, the span-relative score is always 1.0 on both axes, so
    a 1-pixel y-gap ties a 256-pixel x-gap and picks arbitrarily. Median
    normalization asks "is this gap large compared to a typical panel in
    this axis?", which correctly picks the vertical split.
    """
    if len(panels) < 2:
        return None
    widths = sorted(p.xyxy[2] - p.xyxy[0] for p in panels)
    heights = sorted(p.xyxy[3] - p.xyxy[1] for p in panels)
    median_w = widths[len(widths) // 2]
    median_h = heights[len(heights) // 2]
    best: tuple[float, str, float] | None = None
    for axis, get_center, median_dim in (
        ("horizontal", _cy, median_h),
        ("vertical", _cx, median_w),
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
        score = max_gap / median_dim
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
    # centers still cluster clearly into columns or rows.
    soft = _find_center_gap_cut(panels)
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
        # Text rows are looser than panel rows — balloons rarely align
        # perfectly at their top edges. Row-group on boxes only, then
        # re-attach bridge metadata.
        boxes = [b for b, _ in bucket]
        meta = {id(b): bi for b, bi in bucket}
        ordered: list[tuple[Box, int | None]] = []
        for row in _row_group(boxes, row_tolerance_frac=0.3):
            row.sort(key=lambda b: -b.xyxy[2])  # right to left
            for b in row:
                ordered.append((b, meta[id(b)]))
        ordered_buckets.append(ordered)
    return ordered_buckets
