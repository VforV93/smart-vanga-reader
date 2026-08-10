from svr.labels.schema import Box
from svr.reader.order import (
    assign_texts_to_panels,
    assign_texts_with_bridges,
    order_panels,
)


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


def test_tall_right_panel_over_stacked_left_panels():
    # Regression: page 38. A tall right panel spans two rows on the left.
    # Naive row-grouping lumps everything into one row and interleaves wrong;
    # recursive X-Y cut correctly reads: tall right, then top-left, then
    # bottom-left.
    tall_right = _panel(330, 475, 743, 1118)
    top_left = _panel(3, 483, 330, 666)     # "EEP" panel (above)
    bottom_left = _panel(0, 684, 333, 1200)  # panel below EEP
    order = [x.xyxy for x in order_panels([bottom_left, tall_right, top_left])]
    assert order == [tall_right.xyxy, top_left.xyxy, bottom_left.xyxy]


def test_tall_left_panel_beside_stacked_right_panels():
    # Regression: page 39. A tall left panel spans two rows of right panels.
    # Correct order: top-right, then middle-right, then tall-left.
    tall_left = _panel(34, 3, 543, 651)
    top_right = _panel(545, 120, 795, 413)
    mid_right = _panel(537, 436, 798, 657)
    order = [x.xyxy for x in order_panels([mid_right, tall_left, top_right])]
    assert order == [top_right.xyxy, mid_right.xyxy, tall_left.xyxy]


def test_big_panel_overlapping_left_column_still_reads_top_to_bottom():
    # Regression: page 30. Big right panel's left edge (x=178) overlaps the
    # left column's right edges (up to x=255), so no strict vertical cut
    # exists. Panels centers are still cleanly separated: right vs left.
    big = _panel(178, 0, 755, 1198)
    top_left = _panel(2, 2, 195, 322)
    mid_left = _panel(0, 344, 227, 825)
    bot_left = _panel(3, 837, 255, 1197)
    order = [x.xyxy for x in order_panels([bot_left, big, mid_left, top_left])]
    assert order == [big.xyxy, top_left.xyxy, mid_left.xyxy, bot_left.xyxy]


def test_bottom_row_three_panels_reads_right_center_left():
    # Regression: page 42 bottom row. p5 (center) and p6 (right) have y1s
    # 3 pixels apart, so soft cut fires between them. Vertical (x) gap is
    # ~256px vs y gap of 1px — vertical must win so we read right->left.
    p5_center = _panel(272, 894, 623, 1200)
    p6_right = _panel(606, 897, 800, 1198)
    p7_left = _panel(50, 898, 259, 1198)
    order = [x.xyxy for x in order_panels([p5_center, p6_right, p7_left])]
    assert order == [p6_right.xyxy, p5_center.xyxy, p7_left.xyxy]


def test_full_seven_panel_page_38_layout():
    # End-to-end regression: page 38's full 7-panel layout.
    p1 = _panel(482, 0, 743, 291)      # top-right
    p2 = _panel(0, 1, 478, 291)        # top-left
    p3 = _panel(382, 312, 738, 463)    # mid-right
    p4 = _panel(1, 314, 383, 463)      # mid-left
    p5 = _panel(330, 475, 743, 1118)   # tall right
    p6 = _panel(0, 684, 333, 1200)     # bottom-left
    p7 = _panel(3, 483, 330, 666)      # above bottom-left
    order = [x.xyxy for x in order_panels([p6, p1, p5, p2, p4, p7, p3])]
    assert order == [p1.xyxy, p2.xyxy, p3.xyxy, p4.xyxy, p5.xyxy, p7.xyxy, p6.xyxy]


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


def test_bridge_bubble_straddles_two_panels():
    # Two side-by-side panels in reading order: right one is index 0, left is 1.
    right = _panel(120, 0, 220, 100)
    left = _panel(0, 0, 100, 100)
    panels = order_panels([left, right])  # [right, left]
    # A bubble straddling the gutter: 60% in right panel, 40% in left panel.
    # xyxy=(60, 20, 180, 60): area 120*40 = 4800; right ∩ = 60*40 = 2400 (50%);
    # left ∩ = 40*40 = 1600 (33%). Both >= 0.2 threshold.
    bridge = _text(60, 20, 180, 60)
    buckets = assign_texts_with_bridges(panels, [bridge])
    # Primary is right (panel 0), bridge sibling is left (panel 1).
    assert len(buckets[0]) == 1
    assert buckets[0][0][0].xyxy == bridge.xyxy
    assert buckets[0][0][1] == 1
    assert buckets[1] == []


def test_bridge_detected_via_pad_when_bubble_ends_short_of_neighbour():
    # Regression: page 44. Magi trimmed the text box tight, leaving a 3-pixel
    # gap between the bubble bottom (y=972) and panel 4's top (y=975). The
    # balloon visually spans both panels; the reader should still stop on it
    # during the transition.
    p3 = _panel(558, 597, 798, 956)
    p4 = _panel(542, 975, 798, 1200)
    panels = order_panels([p3, p4])  # top-panel first
    bubble = _text(577, 899, 642, 972)
    buckets = assign_texts_with_bridges(panels, [bubble])
    primary_idx = panels.index(p3)
    sibling_idx = panels.index(p4)
    assert len(buckets[primary_idx]) == 1
    assert buckets[primary_idx][0][1] == sibling_idx


def test_bridge_pad_does_not_fire_for_bubble_fully_inside_primary():
    # Regression: page 54 panel 5 bubble at [294,660,372,753]. Panel 5 is
    # [10,639,376,1039] so the bubble is 100% inside primary, but its right
    # edge sits 2 pixels from panel 4's left edge (374). The padded
    # fallback must not fire — the bubble doesn't cross a panel boundary.
    p4 = _panel(374, 630, 537, 1192)
    p5 = _panel(10, 639, 376, 1039)
    panels = order_panels([p4, p5])
    bubble = _text(294, 660, 372, 753)
    buckets = assign_texts_with_bridges(panels, [bubble])
    primary_idx = panels.index(p5)
    assert buckets[primary_idx][0][1] is None


def test_bridge_ignored_when_sibling_overlap_below_threshold():
    right = _panel(120, 0, 220, 100)
    left = _panel(0, 0, 100, 100)
    panels = order_panels([left, right])
    # Bubble squarely in right panel, only nicks the left one:
    # xyxy=(90, 20, 180, 60): area 90*40=3600; left ∩ = 10*40=400 (11%).
    almost = _text(90, 20, 180, 60)
    buckets = assign_texts_with_bridges(panels, [almost])
    assert buckets[0][0][1] is None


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


def test_within_panel_tall_left_bubble_reads_column_first():
    # Regression: BnHA chapter 1 page 17, single-panel page with 4
    # balloons. The tall left balloon vertically overlaps both right-
    # column balloons; naive row-grouping merges the three into one row
    # and reads top-right → top-left → middle-right, breaking the
    # sentence flow ("THE AIM TO PASS! AMERICAN DREAM PLAN" continues
    # into "WAS SUPPOSED TO GET YOU TO..."). Column-first cutting
    # correctly reads down the right column before jumping left.
    p = _panel(0, 0, 750, 1400)
    top_right = _text(430, 80, 690, 380)   # "THE AIM TO PASS…"
    top_left = _text(30, 80, 350, 550)     # "YOU'RE NOT FOLLOWING…" (tall)
    mid_right = _text(400, 440, 640, 900)  # "WAS SUPPOSED TO GET YOU TO…"
    small = _text(130, 720, 200, 830)      # small SFX-shape balloon
    buckets = assign_texts_to_panels(
        [p], [top_left, small, top_right, mid_right]
    )
    assert [t.xyxy for t in buckets[0]] == [
        top_right.xyxy, mid_right.xyxy, top_left.xyxy, small.xyxy,
    ]
