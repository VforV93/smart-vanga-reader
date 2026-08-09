"""Reading-order utilities.

Manga is read **right-to-left, top-to-bottom**: from the top-right panel,
across to the left, then down to the next row. Within a panel, dialogue
generally reads the same way, though we use a simpler top-to-bottom sort
which handles the common cases and errs conservatively.

Two functions live here:

    order_panels(panels)                       -> list ordered R->L, T->B
    assign_texts_to_panels(panels, texts)      -> list[list[Box]] per panel,
                                                  each already in reading order

Panel ordering is deliberately a heuristic (row-grouping + right-x sort)
rather than the Magi DAG algorithm — good enough for standard layouts,
and pure Python so it stays trivially testable.
"""

from __future__ import annotations

from svr.labels.schema import Box


def _row_group(panels: list[Box], row_tolerance_frac: float = 0.5) -> list[list[Box]]:
    """Bucket panels into rows by vertical overlap.

    Two panels belong to the same row if the vertical overlap between them
    exceeds ``row_tolerance_frac`` of the shorter panel's height.
    """
    remaining = sorted(panels, key=lambda b: b.xyxy[1])  # sort by top y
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
    # Sort rows top-down by the row's top edge.
    rows.sort(key=lambda r: min(b.xyxy[1] for b in r))
    return rows


def order_panels(panels: list[Box]) -> list[Box]:
    """Return panels in manga reading order (right-to-left, top-to-bottom)."""
    ordered: list[Box] = []
    for row in _row_group(panels):
        # Right-to-left within a row: sort by right edge descending.
        row.sort(key=lambda b: -b.xyxy[2])
        ordered.extend(row)
    return ordered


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
) -> list[list[tuple[Box, int | None]]]:
    """Like :func:`assign_texts_to_panels`, but each entry is ``(box, bridge_to)``.

    ``bridge_to`` is the index of a second panel that the box also
    overlaps by at least ``bridge_threshold`` of its own area. It's the
    non-primary panel with the highest containment (typically the
    reading-order neighbour). ``None`` for ordinary single-panel bubbles.

    A text box is assigned to its **primary** panel — the one containing
    the largest fraction of it — as long as that fraction is at least
    ``containment_threshold``. Bridge annotation is additive: the bubble
    still appears once, in its primary panel's bucket, with the sibling
    panel index recorded so the reader can pause on it during the
    transition.
    """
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
        # Bridge = highest-fraction non-primary panel above bridge_threshold.
        bridge_i: int | None = None
        bridge_frac = 0.0
        for i, f in enumerate(fracs):
            if i == best_i:
                continue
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
