"""Tall pages: the sliding window, and putting its boxes back together."""

from PIL import Image

from svr.core.schema import Box
from svr.detect.tall_page import detect_tall_page, is_tall_page


def _box(x1, y1, x2, y2, cls="panel", score=0.9):
    return Box(cls, (float(x1), float(y1), float(x2), float(y2)), score=score)


def _detector(*things):
    """Sees whatever part of ``things`` is in the window. Row numbers are painted in."""
    heights = []

    def detect(window):
        top = window.getpixel((0, 0))
        heights.append((top, window.height))
        seen = []
        for t in things:
            x1, y1, x2, y2 = t.xyxy
            y1, y2 = max(y1 - top, 0), min(y2 - top, window.height)
            if y1 < y2:
                seen.append(_box(x1, y1, x2, y2, t.cls, t.score))
        return seen

    return detect, heights


def _page(height, width=100):
    page = Image.new("I", (width, height))
    for y in range(height):
        page.paste(y, (0, y, width, y + 1))
    return page


def test_only_tall_pages_use_the_window():
    assert is_tall_page(800, 4000)
    for size in ((800, 1200), (800, 1280), (800, 1700), (1654, 1170)):
        assert not is_tall_page(*size)


def test_windows_overlap_by_half_and_the_last_ends_with_the_page():
    detect, windows = _detector()
    detect_tall_page(_page(450), detect)
    assert windows == [(0, 200), (100, 200), (200, 200), (250, 200)]


def test_a_box_seen_in_two_windows_is_returned_once():
    balloon = _box(10, 120, 60, 180, "speech_balloon")
    detect, _ = _detector(balloon)
    assert detect_tall_page(_page(400), detect) == [balloon]


def test_a_part_gives_way_to_the_whole_box():
    text = _box(10, 180, 60, 230, "text")
    detect, _ = _detector(text)
    assert detect_tall_page(_page(400), detect) == [text]


def test_a_panel_taller_than_the_window_is_joined():
    panel = _box(5, 30, 95, 570)
    detect, _ = _detector(panel)
    assert detect_tall_page(_page(600), detect) == [panel]


def test_panels_side_by_side_are_not_joined():
    left, right = _box(0, 30, 45, 570), _box(55, 30, 100, 570)
    detect, _ = _detector(left, right)
    assert detect_tall_page(_page(600), detect) == [left, right]
