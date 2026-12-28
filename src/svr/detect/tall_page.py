"""Detect a page much taller than it is wide, such as a stretch of a webtoon.

The model sees every image at about 800x1333, so on a tall page everything shrinks until
nothing is found. A window is slid down the page instead, and each position is detected
as a page of its own. Windows overlap by half, so a box no taller than the page is wide
lies whole in at least one of them. A taller one is joined from its parts.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

from PIL import Image

from svr.core.geometry import iou
from svr.core.schema import Box

# Height / width. The tallest ordinary page is about 1.6.
_MIN_RATIO = 2.2
# Window height and how far it moves, as a share of the page width.
_WINDOW = 2.0
_STEP = 1.0
# A box ending this close to a window's edge, as a share of the width, is taken as cut.
_EDGE = 0.01

# Two boxes are the same thing if they overlap this much (intersection over union).
_SAME = 0.5
# A cut box is a part of another if this much of it lies inside.
_INSIDE = 0.7
# Two parts of one tall box have the same sides: overlap of their widths, over the union.
_SAME_SIDES = 0.7


@dataclass(frozen=True)
class _Found:
    box: Box
    cut_top: bool
    cut_bottom: bool

    @property
    def cut(self) -> bool:
        return self.cut_top or self.cut_bottom


def is_tall_page(width: int, height: int) -> bool:
    return height / width > _MIN_RATIO


def detect_tall_page(
    image: Image.Image, detect: Callable[[Image.Image], list[Box]]
) -> list[Box]:
    width, height = image.size
    window, edge = round(width * _WINDOW), width * _EDGE
    found = []
    for top in _tops(height, window, round(width * _STEP)):
        bottom = top + window
        for box in detect(image.crop((0, top, width, bottom))):
            x1, y1, x2, y2 = box.xyxy
            found.append(
                _Found(
                    replace(box, xyxy=(x1, y1 + top, x2, y2 + top)),
                    cut_top=top > 0 and y1 <= edge,
                    cut_bottom=bottom < height and y2 >= window - edge,
                )
            )
    boxes = []
    for cls in dict.fromkeys(f.box.cls for f in found):
        boxes += _merge([f for f in found if f.box.cls == cls])
    return boxes


def _tops(height: int, window: int, step: int) -> list[int]:
    """Where each window starts. The last one ends with the page."""
    last = height - window
    return [*range(0, last, step), last]


def _merge(found: list[_Found]) -> list[Box]:
    """One box for each thing seen in several windows. All are of one class."""
    whole: list[Box] = []
    for f in sorted(found, key=lambda f: -f.box.score):
        if not f.cut and all(iou(f.box.xyxy, w.xyxy) < _SAME for w in whole):
            whole.append(f.box)
    parts = [f for f in found if f.cut and all(_inside(f.box, w) < _INSIDE for w in whole)]
    return whole + [f.box for f in _join(parts)]


def _join(parts: list[_Found]) -> list[_Found]:
    joined: list[_Found] = []
    for part in sorted(parts, key=lambda f: f.box.xyxy[1]):
        for i, above in enumerate(joined):
            if _continues(above, part):
                joined[i] = _union(above, part)
                break
        else:
            joined.append(part)
    return joined


def _continues(above: _Found, below: _Found) -> bool:
    a, b = above.box.xyxy, below.box.xyxy
    shared = min(a[2], b[2]) - max(a[0], b[0])
    sides = shared / (max(a[2], b[2]) - min(a[0], b[0]))
    return b[1] <= a[3] and sides >= _SAME_SIDES


def _union(above: _Found, below: _Found) -> _Found:
    a, b = above.box, below.box
    lowest = above if a.xyxy[3] > b.xyxy[3] else below
    xyxy = (
        min(a.xyxy[0], b.xyxy[0]),
        a.xyxy[1],
        max(a.xyxy[2], b.xyxy[2]),
        lowest.box.xyxy[3],
    )
    return _Found(
        replace(a, xyxy=xyxy, score=max(a.score, b.score)), above.cut_top, lowest.cut_bottom
    )


def _inside(part: Box, whole: Box) -> float:
    """How much of ``part`` lies inside ``whole``."""
    ax1, ay1, ax2, ay2 = part.xyxy
    bx1, by1, bx2, by2 = whole.xyxy
    shared = max(0.0, min(ax2, bx2) - max(ax1, bx1)) * max(0.0, min(ay2, by2) - max(ay1, by1))
    return shared / ((ax2 - ax1) * (ay2 - ay1))
