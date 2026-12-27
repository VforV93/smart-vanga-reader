"""Double pages: when they are split, and in which order they are read."""

from PIL import Image

from svr.core.order import order_page_panels
from svr.core.schema import Box
from svr.detect.double_page import detect_page, find_gap

GREY = (128, 128, 128)


def _box(x1, y1, x2, y2, score=1.0):
    return Box("panel", (float(x1), float(y1), float(x2), float(y2)), score=score)


def _spread(gap=None):
    image = Image.new("RGB", (1600, 1200), GREY)
    if gap:
        image.paste("white", (gap[0], 0, gap[1], 1200))
    return image


class _Detector:
    """Finds one fixed panel and remembers the size of every image it was given."""

    def __init__(self, panel):
        self.panel, self.sizes = panel, []

    def __call__(self, image):
        self.sizes.append(image.size)
        return [self.panel]


def test_the_cut_is_at_the_gap_and_boxes_return_to_their_place():
    detect = _Detector(_box(10, 20, 300, 400))
    boxes = detect_page(_spread(gap=(780, 800)), detect)
    assert detect.sizes == [(1600, 1200), (799, 1200), (801, 1200)]
    assert [b.xyxy for b in boxes] == [(10, 20, 300, 400), (809, 20, 1099, 400)]


def test_the_middle_is_cut_unless_a_panel_crosses_it():
    apart, across = _Detector(_box(10, 20, 700, 400)), _Detector(_box(10, 20, 1500, 400))
    assert len(detect_page(_spread(), apart)) == 2
    assert apart.sizes == [(1600, 1200), (800, 1200), (800, 1200)]
    assert detect_page(_spread(), across) == [across.panel]
    # A drawing over both pages can have a blank column of its own.
    assert detect_page(_spread(gap=(780, 800)), across) == [across.panel]
    unsure = _Detector(_box(10, 20, 1500, 400, score=0.1))
    detect_page(_spread(), unsure)
    assert len(unsure.sizes) == 3


def test_other_shapes_are_detected_whole():
    for size in ((800, 1200), (800, 709), (800, 327), (800, 9000)):
        detect = _Detector(_box(0, 0, 10, 10))
        detect_page(Image.new("RGB", size, "white"), detect)
        assert detect.sizes == [size]


def test_a_gap_far_from_the_middle_is_not_the_fold():
    assert find_gap(_spread(gap=(400, 440))) is None


def test_the_right_page_is_finished_before_the_left_one():
    rows = [(0, 380), (400, 780), (800, 1180)]
    right = [_box(820, top, 1580, bottom) for top, bottom in rows]
    left = [_box(20, top, 780, bottom) for top, bottom in rows]
    mixed = [p for pair in zip(left, right, strict=True) for p in pair]
    assert order_page_panels(mixed, 1600, 1200) == right + left


def test_a_panel_across_both_pages_keeps_them_in_one_order():
    across = _box(20, 0, 1580, 380)
    right, left = _box(820, 400, 1580, 1180), _box(20, 400, 780, 1180)
    assert order_page_panels([left, right, across], 1600, 1200) == [across, right, left]


def test_a_single_page_is_still_read_row_by_row():
    top_right, top_left = _box(410, 0, 790, 380), _box(10, 0, 390, 380)
    low_right, low_left = _box(410, 400, 790, 780), _box(10, 400, 390, 780)
    panels = [low_left, top_left, low_right, top_right]
    assert order_page_panels(panels, 800, 1200) == [top_right, top_left, low_right, low_left]
