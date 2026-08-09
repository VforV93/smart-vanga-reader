from svr.labels.schema import Box
from svr.reader.order import assign_texts_to_panels, order_panels


def _panel(x1, y1, x2, y2):
    return Box("panel", (float(x1), float(y1), float(x2), float(y2)))


def _text(x1, y1, x2, y2, cls="speech_balloon"):
    return Box(cls, (float(x1), float(y1), float(x2), float(y2)))


def test_two_panel_row_reads_right_first():
    left = _panel(0, 0, 100, 100)
    right = _panel(120, 0, 220, 100)
    assert [b.xyxy for b in order_panels([left, right])] == [right.xyxy, left.xyxy]


def test_two_rows_top_row_before_bottom():
    tl = _panel(0, 0, 100, 100)
    tr = _panel(120, 0, 220, 100)
    bl = _panel(0, 120, 100, 220)
    br = _panel(120, 120, 220, 220)
    order = [b.xyxy for b in order_panels([bl, tr, br, tl])]
    assert order == [tr.xyxy, tl.xyxy, br.xyxy, bl.xyxy]


def test_row_grouping_survives_small_vertical_misalignment():
    # Panels don't line up perfectly but overlap heavily vertically.
    a = _panel(0, 5, 100, 100)
    b = _panel(120, 0, 220, 95)
    order = [x.xyxy for x in order_panels([a, b])]
    assert order == [b.xyxy, a.xyxy]


def test_disjoint_rows_not_merged():
    top = _panel(0, 0, 200, 90)
    bottom = _panel(0, 110, 200, 200)
    order = [x.xyxy for x in order_panels([bottom, top])]
    assert order == [top.xyxy, bottom.xyxy]


def test_assign_texts_uses_containment():
    p1 = _panel(0, 0, 100, 100)
    p2 = _panel(100, 0, 200, 100)
    inside_p1 = _text(10, 10, 40, 40)
    inside_p2 = _text(110, 10, 140, 40)
    on_border = _text(90, 40, 110, 60)  # ~50/50 between panels
    outside = _text(300, 300, 350, 350)  # gutter/off-panel
    buckets = assign_texts_to_panels(
        [p1, p2], [inside_p1, inside_p2, on_border, outside]
    )
    # Border box splits 50/50; ties broken by insertion order -> p1 wins.
    assert {t.xyxy for t in buckets[0]} == {inside_p1.xyxy, on_border.xyxy}
    assert [t.xyxy for t in buckets[1]] == [inside_p2.xyxy]
    # The fully-outside box was dropped.
    total_assigned = sum(len(b) for b in buckets)
    assert total_assigned == 3


def test_within_panel_disjoint_rows_read_top_to_bottom():
    p = _panel(0, 0, 200, 300)
    top = _text(10, 10, 50, 40)
    middle = _text(120, 100, 180, 130)
    bottom = _text(10, 200, 60, 240)
    buckets = assign_texts_to_panels([p], [middle, bottom, top])
    assert [t.xyxy for t in buckets[0]] == [top.xyxy, middle.xyxy, bottom.xyxy]


def test_within_panel_same_row_reads_right_to_left():
    # Four narration boxes strung across the top of a wide panel, at
    # slightly different y1s (as real balloons usually are).
    p = _panel(0, 0, 800, 400)
    a = _text(20, 10, 120, 200)    # far left
    b = _text(200, 15, 300, 200)   # left-center
    c = _text(400, 5, 500, 200)    # right-center
    d = _text(600, 20, 700, 200)   # far right
    buckets = assign_texts_to_panels([p], [a, c, b, d])
    # All in the same visual row -> right-to-left.
    assert [t.xyxy for t in buckets[0]] == [d.xyxy, c.xyxy, b.xyxy, a.xyxy]


def test_within_panel_two_rows_top_row_first_each_r_to_l():
    p = _panel(0, 0, 800, 800)
    top_right = _text(600, 20, 700, 100)
    top_left = _text(50, 30, 150, 100)
    bottom_right = _text(600, 500, 700, 600)
    bottom_left = _text(50, 510, 150, 600)
    buckets = assign_texts_to_panels(
        [p], [bottom_left, top_left, bottom_right, top_right]
    )
    assert [t.xyxy for t in buckets[0]] == [
        top_right.xyxy, top_left.xyxy, bottom_right.xyxy, bottom_left.xyxy,
    ]
