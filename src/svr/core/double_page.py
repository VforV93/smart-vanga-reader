"""Recognise an image that is two facing pages scanned as one.

Shared by detection, which looks at each page on its own, and by reading order,
which finishes the right page before starting the left one.
"""

from __future__ import annotations

from svr.core.schema import Box

# Width / height. Two manga pages side by side are 1.3 to 1.5; a single page is about
# 0.7. The upper limit leaves out banners and thin slices of a webtoon.
_MIN_RATIO = 1.2
_MAX_RATIO = 1.8

# A panel must reach this far past the middle, as a share of the image width, to count as
# drawn across both pages. Detected edges and scans are never exactly centred.
_CROSSING_MARGIN = 0.03


def is_double_page(width: int, height: int) -> bool:
    return _MIN_RATIO <= width / height <= _MAX_RATIO


def crosses_middle(panels: list[Box], width: int) -> bool:
    """Whether any panel is drawn across both pages, so they must be kept together."""
    left, right = width * (0.5 - _CROSSING_MARGIN), width * (0.5 + _CROSSING_MARGIN)
    return any(p.xyxy[0] < left and p.xyxy[2] > right for p in panels)
