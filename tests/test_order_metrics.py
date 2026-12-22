"""Reading-order eval: schema loading + metric behaviour."""

from __future__ import annotations

import json

from svr.core.schema import Annotation, Box, load_labelme
from svr.eval.order_metrics import evaluate_order, kendall_tau

# ── Kendall τ ──────────────────────────────────────────────────────────

def test_kendall_tau_sorted_is_one():
    assert kendall_tau([1, 2, 3, 4]) == 1.0


def test_kendall_tau_reversed_is_minus_one():
    assert kendall_tau([4, 3, 2, 1]) == -1.0


def test_kendall_tau_single_swap():
    # One inversion out of 6 pairs -> (5 - 1) / 6.
    assert abs(kendall_tau([1, 2, 4, 3]) - (4 / 6)) < 1e-9


def test_kendall_tau_short_sequence():
    assert kendall_tau([]) == 1.0
    assert kendall_tau([42]) == 1.0


# ── Labelme loader picks up ordering fields ────────────────────────────

def test_labelme_reads_group_id_and_description(tmp_path):
    doc = {
        "imagePath": "007.webp",
        "imageWidth": 100,
        "imageHeight": 100,
        "shapes": [
            {"label": "panel", "points": [[0, 0], [50, 50]], "group_id": 2},
            {
                "label": "speech_balloon",
                "points": [[10, 10], [20, 20]],
                "group_id": 2,
                "description": "1",
            },
            # Character: group_id ignored (not order-relevant).
            {"label": "character", "points": [[30, 30], [40, 40]], "group_id": 99},
            # Text without ordering — both fields stay None.
            {"label": "sfx", "points": [[60, 60], [70, 70]]},
        ],
    }
    p = tmp_path / "007.json"
    p.write_text(json.dumps(doc))
    ann = load_labelme(p)

    by_cls = {b.cls: b for b in ann.boxes if b.cls != "sfx"}
    assert by_cls["panel"].panel_group == 2
    assert by_cls["panel"].order == 2
    assert by_cls["speech_balloon"].panel_group == 2
    assert by_cls["speech_balloon"].order == 1
    assert by_cls["character"].panel_group is None
    assert by_cls["character"].order is None

    sfx = next(b for b in ann.boxes if b.cls == "sfx")
    assert sfx.panel_group is None and sfx.order is None


def test_labelme_bad_description_becomes_none(tmp_path):
    doc = {
        "imagePath": "x.webp",
        "imageWidth": 100,
        "imageHeight": 100,
        "shapes": [
            {
                "label": "speech_balloon",
                "points": [[10, 10], [20, 20]],
                "group_id": 1,
                "description": "not-an-int",
            },
        ],
    }
    p = tmp_path / "x.json"
    p.write_text(json.dumps(doc))
    ann = load_labelme(p)
    assert ann.boxes[0].panel_group == 1
    assert ann.boxes[0].order is None


# ── Order evaluator ────────────────────────────────────────────────────
#
# The following tests use a simple 2-row-of-2 layout where the reader's
# order_panels() produces the expected R→L, T→B sequence: p_TR, p_TL,
# p_BR, p_BL. Predictions are placed slightly offset from GT so IoU
# matching is unambiguous.


def _panel(x1, y1, x2, y2, *, group=None, order=None, score=1.0):
    return Box(cls="panel", xyxy=(x1, y1, x2, y2), score=score,
               panel_group=group, order=order)


def _balloon(x1, y1, x2, y2, *, group=None, order=None, score=1.0):
    return Box(cls="speech_balloon", xyxy=(x1, y1, x2, y2), score=score,
               panel_group=group, order=order)


def _gt_page():
    # Panels: top-right(1), top-left(2), bottom-right(3), bottom-left(4).
    panels = [
        _panel(500, 0, 900, 400, group=1, order=1),
        _panel(0, 0, 400, 400, group=2, order=2),
        _panel(500, 500, 900, 900, group=3, order=3),
        _panel(0, 500, 400, 900, group=4, order=4),
    ]
    # Two texts in panel 2 (top-left): the right one is read first.
    texts = [
        _balloon(300, 100, 380, 180, group=2, order=1),
        _balloon(20, 100, 100, 180, group=2, order=2),
        # Panel 3 has one text (single-text panel — no τ contribution).
        _balloon(600, 600, 700, 700, group=3, order=1),
    ]
    return Annotation(image="p.jpg", width=1000, height=1000, boxes=panels + texts)


def _pred_page(shuffle_texts=False):
    # Same geometry as GT, slightly nudged so IoU is well above 0.5.
    panels = [
        _panel(495, 5, 895, 395),
        _panel(5, 5, 395, 395),
        _panel(495, 505, 895, 895),
        _panel(5, 505, 395, 895),
    ]
    balloon_a = _balloon(295, 105, 375, 175)  # top-left panel, right side
    balloon_b = _balloon(25, 105, 95, 175)     # top-left panel, left side
    balloon_c = _balloon(605, 605, 695, 695)   # bottom-right panel
    texts = (
        [balloon_b, balloon_a, balloon_c]
        if shuffle_texts
        else [balloon_a, balloon_b, balloon_c]
    )
    return Annotation(image="p.jpg", width=1000, height=1000, boxes=panels + texts)


def test_evaluate_order_perfect_on_aligned_layout():
    gt = {"p.jpg": _gt_page()}
    pred = {"p.jpg": _pred_page()}
    report = evaluate_order(gt, pred)

    page = report.per_page["p.jpg"]
    assert page.n_matched_panels == 4
    assert page.panel_kendall_tau == 1.0
    assert page.text_panel_assignment_acc == 1.0
    # Panel 2 has 2 matched texts in correct pred order → τ = 1.0.
    assert page.text_kendall_tau_mean == 1.0

    assert report.panel_kendall_tau == 1.0
    assert report.text_panel_assignment_acc == 1.0
    assert report.text_kendall_tau == 1.0


def test_evaluate_order_detects_wrong_text_order():
    # Deliberately "unnatural" GT: two vertically stacked balloons in
    # panel 1 (top-right) whose GT reading order is bottom-then-top. The
    # reader always reads top-to-bottom, so it should disagree fully —
    # τ = -1 for that panel.
    panels_gt = [_panel(500, 0, 900, 400, group=1, order=1)]
    texts_gt = [
        _balloon(600, 250, 700, 350, group=1, order=1),  # bottom, GT says first
        _balloon(600, 50, 700, 150, group=1, order=2),   # top,    GT says second
    ]
    gt = {"p.jpg": Annotation(
        image="p.jpg", width=1000, height=1000, boxes=panels_gt + texts_gt
    )}
    panels_pred = [_panel(495, 5, 895, 395)]
    texts_pred = [
        _balloon(605, 255, 695, 345),  # bottom
        _balloon(605, 55, 695, 145),   # top
    ]
    pred = {"p.jpg": Annotation(
        image="p.jpg", width=1000, height=1000, boxes=panels_pred + texts_pred
    )}
    report = evaluate_order(gt, pred)
    page = report.per_page["p.jpg"]
    assert page.panel_kendall_tau == 1.0
    # Reader outputs top-then-bottom → matched to GT order (2, 1) → τ = -1.
    assert page.text_kendall_tau_mean == -1.0


def test_evaluate_order_detects_wrong_panel_assignment():
    # Two adjacent GT panels. Pred has both panels but drops the
    # boundary a lot — the text that GT assigns to panel 1 now
    # geometrically sits in pred's panel 2 (its center crosses the
    # shifted boundary). Text→panel accuracy should drop even though
    # the text itself is detected fine.
    panels_gt = [
        _panel(400, 0, 900, 400, group=1, order=1),  # GT panel 1: wide right
        _panel(0, 0, 400, 400, group=2, order=2),    # GT panel 2: narrow left
    ]
    text_gt = _balloon(410, 100, 490, 200, group=1, order=1)  # sits in GT p1
    gt = {"p.jpg": Annotation(
        image="p.jpg", width=1000, height=1000, boxes=[*panels_gt, text_gt]
    )}
    # Pred panels: same right panel, but its left edge is pushed to 500
    # and pred's left panel now extends to 500. IoU still comfortably
    # above 0.5 (400px of shared width vs 500px union each) so matching
    # holds — but the text at (410..490) now lies in pred's *left* panel.
    panels_pred = [
        _panel(500, 0, 900, 400),
        _panel(0, 0, 500, 400),
    ]
    text_pred = _balloon(415, 105, 485, 195)  # matches GT text by IoU
    pred = {"p.jpg": Annotation(
        image="p.jpg", width=1000, height=1000, boxes=[*panels_pred, text_pred]
    )}
    report = evaluate_order(gt, pred)
    page = report.per_page["p.jpg"]
    assert page.n_matched_texts == 1
    assert page.n_text_panel_correct == 0
    assert page.text_panel_assignment_acc == 0.0


def test_evaluate_order_skips_pages_without_gt_ordering():
    # GT has no order fields → page produces no metrics.
    gt_ann = _gt_page()
    stripped = Annotation(
        image=gt_ann.image,
        width=gt_ann.width,
        height=gt_ann.height,
        boxes=[
            Box(cls=b.cls, xyxy=b.xyxy, score=b.score) for b in gt_ann.boxes
        ],
    )
    report = evaluate_order({"p.jpg": stripped}, {"p.jpg": _pred_page()})
    assert report.per_page == {}
    assert report.panel_kendall_tau is None
    assert report.text_panel_assignment_acc is None
