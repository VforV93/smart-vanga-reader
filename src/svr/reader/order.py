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

    A text box is assigned to the panel that contains the largest fraction
    of it. If no panel contains at least ``containment_threshold`` of a
    text box, it's dropped (i.e. it lives in the gutter / bleed / outside
    any panel and would be shown separately by the reader — not our
    problem here).

    Within-panel order follows manga convention: bubbles are grouped into
    rows by vertical overlap, then within each row read right-to-left,
    with the top row first. Same logic as panel ordering.
    """
    buckets: list[list[Box]] = [[] for _ in panels]
    for t in texts:
        t_area = _area(t.xyxy)
        if t_area <= 0:
            continue
        best_i = -1
        best_frac = 0.0
        for i, p in enumerate(panels):
            frac = _intersection_area(t.xyxy, p.xyxy) / t_area
            if frac > best_frac:
                best_frac = frac
                best_i = i
        if best_i >= 0 and best_frac >= containment_threshold:
            buckets[best_i].append(t)
    for i, bucket in enumerate(buckets):
        # Text rows are looser than panel rows — balloons rarely align
        # perfectly at their top edges.
        ordered: list[Box] = []
        for row in _row_group(bucket, row_tolerance_frac=0.3):
            row.sort(key=lambda b: -b.xyxy[2])  # right to left
            ordered.extend(row)
        buckets[i] = ordered
    return buckets
