from svr.core.geometry import iou
from svr.core.schema import Annotation, Box
from svr.eval.metrics import evaluate


def test_iou_disjoint_is_zero():
    assert iou((0, 0, 10, 10), (20, 20, 30, 30)) == 0.0


def test_iou_identical_is_one():
    assert iou((0, 0, 10, 10), (0, 0, 10, 10)) == 1.0


def test_iou_half_overlap():
    # Two 10x10 boxes overlapping in a 5x10 strip.
    # inter = 50, union = 100 + 100 - 50 = 150 -> 1/3
    assert abs(iou((0, 0, 10, 10), (5, 0, 15, 10)) - (50 / 150)) < 1e-9


def _page(name, boxes):
    return Annotation(image=name, width=100, height=100, boxes=boxes)


def test_perfect_predictions_give_ap_one():
    gt = {
        "p1.jpg": _page(
            "p1.jpg",
            [
                Box("panel", (0, 0, 40, 40)),
                Box("panel", (50, 50, 90, 90)),
            ],
        )
    }
    pred = {
        "p1.jpg": _page(
            "p1.jpg",
            [
                Box("panel", (0, 0, 40, 40), score=0.9),
                Box("panel", (50, 50, 90, 90), score=0.8),
            ],
        )
    }
    report = evaluate(gt, pred)
    panel = report.per_class["panel"]
    assert panel.tp == 2 and panel.fp == 0
    assert panel.precision == 1.0
    assert panel.recall == 1.0
    assert panel.ap == 1.0
    # mAP is averaged only over classes that had GT.
    assert report.map == 1.0


def test_extra_prediction_counts_as_false_positive():
    gt = {"p1.jpg": _page("p1.jpg", [Box("panel", (0, 0, 40, 40))])}
    pred = {
        "p1.jpg": _page(
            "p1.jpg",
            [
                Box("panel", (0, 0, 40, 40), score=0.9),
                Box("panel", (60, 60, 90, 90), score=0.8),  # spurious
            ],
        )
    }
    report = evaluate(gt, pred)
    panel = report.per_class["panel"]
    assert panel.tp == 1 and panel.fp == 1
    assert panel.recall == 1.0
    assert abs(panel.precision - 0.5) < 1e-9


def test_missed_gt_reduces_recall():
    gt = {
        "p1.jpg": _page(
            "p1.jpg",
            [
                Box("panel", (0, 0, 40, 40)),
                Box("panel", (50, 50, 90, 90)),
            ],
        )
    }
    pred = {"p1.jpg": _page("p1.jpg", [Box("panel", (0, 0, 40, 40), score=0.9)])}
    report = evaluate(gt, pred)
    panel = report.per_class["panel"]
    assert panel.tp == 1 and panel.fp == 0
    assert panel.precision == 1.0
    assert panel.recall == 0.5


def test_low_iou_prediction_is_not_a_match():
    gt = {"p1.jpg": _page("p1.jpg", [Box("panel", (0, 0, 100, 100))])}
    # Overlap only in top-left 10x10 -> IoU = 100 / 10000 = 0.01
    pred = {"p1.jpg": _page("p1.jpg", [Box("panel", (-90, -90, 10, 10), score=0.9)])}
    report = evaluate(gt, pred, iou_threshold=0.5)
    panel = report.per_class["panel"]
    assert panel.tp == 0 and panel.fp == 1
    assert panel.recall == 0.0


def test_each_gt_matches_at_most_one_prediction():
    # Two overlapping predictions for a single GT: only the higher-score
    # prediction is a TP.
    gt = {"p1.jpg": _page("p1.jpg", [Box("panel", (0, 0, 40, 40))])}
    pred = {
        "p1.jpg": _page(
            "p1.jpg",
            [
                Box("panel", (0, 0, 40, 40), score=0.9),
                Box("panel", (1, 1, 41, 41), score=0.8),
            ],
        )
    }
    report = evaluate(gt, pred)
    panel = report.per_class["panel"]
    assert panel.tp == 1 and panel.fp == 1


def test_classes_are_independent():
    gt = {
        "p1.jpg": _page(
            "p1.jpg",
            [
                Box("panel", (0, 0, 40, 40)),
                Box("speech_balloon", (10, 10, 20, 20)),
            ],
        )
    }
    # Predict panel correctly but wrong class for balloon (no balloon pred).
    pred = {"p1.jpg": _page("p1.jpg", [Box("panel", (0, 0, 40, 40), score=0.9)])}
    report = evaluate(gt, pred)
    assert report.per_class["panel"].ap == 1.0
    assert report.per_class["speech_balloon"].ap == 0.0
    # mAP averages only classes with GT -> (1.0 + 0.0) / 2 = 0.5
    assert abs(report.map - 0.5) < 1e-9
