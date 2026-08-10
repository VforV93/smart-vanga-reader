import numpy as np

from svr.detect.postprocess import (
    classify_balloon_shape,
    expand_text_to_balloon,
    nms_per_class,
    refine_text_boxes,
    suppress_contained_boxes,
)
from svr.labels.schema import Box


# --- NMS ------------------------------------------------------------------


def test_nms_keeps_higher_score_of_overlapping_same_class():
    a = Box("panel", (0, 0, 100, 100), score=0.9)
    b = Box("panel", (5, 5, 95, 95), score=0.8)  # IoU with a ~ 0.81
    kept = nms_per_class([a, b], iou_threshold=0.5)
    assert kept == [a]


def test_nms_keeps_disjoint_boxes():
    a = Box("panel", (0, 0, 40, 40), score=0.9)
    b = Box("panel", (60, 60, 100, 100), score=0.8)
    kept = nms_per_class([a, b], iou_threshold=0.5)
    assert set(kept) == {a, b}


def test_nms_does_not_suppress_across_classes():
    a = Box("panel", (0, 0, 100, 100), score=0.9)
    b = Box("character", (5, 5, 95, 95), score=0.8)
    kept = nms_per_class([a, b], iou_threshold=0.5)
    assert set(kept) == {a, b}


# --- Containment suppression ---------------------------------------------


def test_containment_drops_smaller_when_nested():
    # Regression: page 19 panel 4 — a thought_balloon detected around a
    # nested speech_balloon (cross-class). We keep the larger, safer box.
    outer = Box("thought_balloon", (519.0, 627.0, 800.0, 794.0), score=1.0)
    inner = Box("speech_balloon", (519.0, 721.0, 608.0, 796.0), score=1.0)
    kept = suppress_contained_boxes([outer, inner], containment_threshold=0.8)
    assert kept == [outer]


def test_containment_keeps_partial_overlap():
    a = Box("speech_balloon", (0, 0, 100, 100), score=1.0)
    b = Box("speech_balloon", (50, 50, 150, 150), score=1.0)  # 25% of a inside b
    kept = suppress_contained_boxes([a, b], containment_threshold=0.8)
    assert set(kept) == {a, b}


def test_containment_fires_across_text_classes():
    # A speech_balloon fully inside a thought_balloon should be dropped —
    # a real Magi failure mode (nested duplicate at two shape classes).
    inner = Box("speech_balloon", (10, 10, 40, 40), score=1.0)
    outer = Box("thought_balloon", (0, 0, 100, 100), score=1.0)
    kept = suppress_contained_boxes([inner, outer], containment_threshold=0.8)
    assert kept == [outer]


def test_containment_collapses_nested_chain_to_largest():
    a = Box("speech_balloon", (10, 10, 30, 30), score=1.0)  # smallest
    b = Box("speech_balloon", (5, 5, 50, 50), score=1.0)    # contains a
    c = Box("speech_balloon", (0, 0, 100, 100), score=1.0)  # contains a and b
    kept = suppress_contained_boxes([c, b, a], containment_threshold=0.8)
    assert kept == [c]


# --- Balloon expansion ----------------------------------------------------


def _page_with_rectangle_balloon(
    balloon_xyxy=(50, 50, 200, 150), text_xyxy=(70, 80, 180, 120)
):
    """Grey page (128) with a white rectangular balloon containing a black-text seed area."""
    img = np.full((300, 300), 128, dtype=np.uint8)
    bx1, by1, bx2, by2 = balloon_xyxy
    img[by1:by2, bx1:bx2] = 255
    # Draw some "text" (black pixels) inside the balloon.
    tx1, ty1, tx2, ty2 = text_xyxy
    img[ty1:ty1 + 3, tx1:tx2] = 0
    img[ty2 - 3:ty2, tx1:tx2] = 0
    return img, balloon_xyxy, text_xyxy


def test_expand_finds_rectangular_balloon():
    img, balloon, text = _page_with_rectangle_balloon()
    result = expand_text_to_balloon(img, tuple(map(float, text)))
    assert result is not None
    expanded, _mask = result
    ex1, ey1, ex2, ey2 = expanded
    bx1, by1, bx2, by2 = balloon
    assert abs(ex1 - bx1) <= 1 and abs(ey1 - by1) <= 1
    assert abs(ex2 - bx2) <= 1 and abs(ey2 - by2) <= 1


def test_expand_returns_none_when_component_is_page_scale():
    # Uniform-white page: the "balloon" is the whole crop, larger than
    # max_expansion allows.
    img = np.full((200, 200), 255, dtype=np.uint8)
    text = (80.0, 80.0, 120.0, 120.0)
    assert expand_text_to_balloon(img, text, max_expansion=3.0) is None


def test_expand_handles_black_background_balloon():
    """Narration boxes are sometimes black-filled with white text."""
    img = np.full((300, 300), 255, dtype=np.uint8)  # white page
    img[50:150, 50:200] = 0  # black rectangular narration box
    img[80:83, 70:180] = 255  # white "text" strokes
    img[117:120, 70:180] = 255
    text = (70.0, 80.0, 180.0, 120.0)
    result = expand_text_to_balloon(img, text)
    assert result is not None
    (ex1, ey1, ex2, ey2), _ = result
    assert abs(ex1 - 50) <= 1 and abs(ex2 - 200) <= 1


# --- Balloon shape classification ----------------------------------------


def test_classify_rectangle_is_narration_box():
    mask = np.zeros((100, 100), dtype=bool)
    mask[10:90, 20:80] = True
    assert classify_balloon_shape(mask) == "narration_box"


def test_classify_ellipse_is_speech_balloon():
    yy, xx = np.mgrid[:100, :100]
    mask = ((xx - 50) ** 2 / 40**2 + (yy - 50) ** 2 / 30**2) <= 1
    assert classify_balloon_shape(mask) == "speech_balloon"


def test_classify_crescent_is_thought_balloon():
    """A crescent has convex hull much larger than its area -> non-convex."""
    yy, xx = np.mgrid[:100, :100]
    big = (xx - 50) ** 2 + (yy - 50) ** 2 <= 40**2
    bite = (xx - 65) ** 2 + (yy - 50) ** 2 <= 35**2
    mask = big & ~bite
    assert classify_balloon_shape(mask) == "thought_balloon"


# --- End-to-end -----------------------------------------------------------


def test_refine_text_boxes_expands_and_reclassifies():
    img, balloon, text = _page_with_rectangle_balloon()
    seed = Box("speech_balloon", tuple(map(float, text)), score=1.0)
    other = Box("sfx", (10.0, 10.0, 20.0, 20.0), score=1.0)
    refined = refine_text_boxes(img, [seed, other])
    # SFX untouched.
    assert any(b.cls == "sfx" and b.xyxy == (10.0, 10.0, 20.0, 20.0) for b in refined)
    # The seed was expanded to the rectangle and reclassified as narration.
    refined_balloon = next(
        b for b in refined if b.cls in {"speech_balloon", "narration_box", "thought_balloon"}
    )
    assert refined_balloon.cls == "narration_box"
    bx1, by1, bx2, by2 = balloon
    ex1, ey1, ex2, ey2 = refined_balloon.xyxy
    assert abs(ex1 - bx1) <= 1 and abs(ex2 - bx2) <= 1
