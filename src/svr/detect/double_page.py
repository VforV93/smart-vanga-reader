"""Detect the two halves of a double page separately.

The model sees every image at about 800x1333, so on a double page everything is a third
smaller than on a single one and small lettering is missed. Each half is detected as a
page of its own and its boxes are moved back onto the whole image.
"""

from __future__ import annotations

from collections.abc import Callable

import numpy as np
from PIL import Image

from svr.core.double_page import crosses_middle, is_double_page
from svr.core.schema import Box

# How far from the middle to look for the gap, as a share of the width.
_SEARCH = 0.06
# A column belongs to the gap if this much of it is nearly white, or nearly black.
_BLANK_SHARE = 0.97
_NEARLY = 24
# Panels less certain than this do not stop a page from being split.
_SURE_PANEL = 0.3


def detect_page(image: Image.Image, detect: Callable[[Image.Image], list[Box]]) -> list[Box]:
    """Run ``detect`` on the image, or on each half if it is a double page.

    The whole image is detected first, and kept whole if a panel lies across the middle.
    A visible gap only decides where to cut: a drawing over both pages can have a blank
    column too.
    """
    if not is_double_page(*image.size):
        return detect(image)
    whole = detect(image)
    panels = [b for b in whole if b.cls == "panel" and b.score >= _SURE_PANEL]
    if crosses_middle(panels, image.width):
        return whole
    fold = find_gap(image) or image.width // 2
    left = detect(image.crop((0, 0, fold, image.height)))
    right = detect(image.crop((fold, 0, image.width, image.height)))
    return left + [_shift(b, fold) for b in right]


def find_gap(image: Image.Image) -> int | None:
    """The blank column nearest the middle, or ``None`` if drawings cover it."""
    middle, reach = image.width // 2, int(image.width * _SEARCH)
    start = middle - reach
    strip = np.asarray(image.convert("L").crop((start, 0, middle + reach, image.height)))
    white = (strip >= 255 - _NEARLY).mean(axis=0)
    black = (strip <= _NEARLY).mean(axis=0)
    blank = np.flatnonzero(np.maximum(white, black) >= _BLANK_SHARE)
    if blank.size == 0:
        return None
    return start + int(blank[np.abs(blank - reach).argmin()])


def _shift(box: Box, dx: int) -> Box:
    x1, y1, x2, y2 = box.xyxy
    return Box(cls=box.cls, xyxy=(x1 + dx, y1, x2 + dx, y2), score=box.score)
