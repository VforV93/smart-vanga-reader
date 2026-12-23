"""Score prediction sets against the hand labels.

Precision, recall and F1 only. Claude gives no confidence per box, and average
precision is meaningless when every score is the same.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from svr.core.schema import Annotation, load_dir
from svr.eval.collapse import collapse_balloon_like
from svr.eval.metrics import evaluate

# The hand labels carry no faces or tails, so those two cannot be scored.
SCORED_CLASSES: tuple[str, ...] = ("panel", "text", "balloon", "character", "sfx")

# Existing prediction sets worth comparing with, relative to data/predictions.
# Sets that are not on this machine are skipped. Two are left out on purpose: the
# ``*_pp`` sets have their text folded into balloons, and stock magi_v2 never tells
# the two apart, so either would score near zero on text for the wrong reason.
BASELINES: dict[str, str] = {
    "Magi v2 ultra (yours)": "magi_v2_ultra_step-12000/chapter-1",
    "Magi v3 (yours)": "magi_v3_lora_v2/chapter-1",
}


def score(
    truth: Mapping[str, Annotation], pred: Mapping[str, Annotation], iou_threshold: float = 0.5
) -> dict:
    """Score ``pred`` on the pages of ``truth``; other predicted pages are ignored.

    Speech, thought and narration boxes count as one ``balloon`` class on both sides.
    """
    report = evaluate(
        {k: collapse_balloon_like(v) for k, v in truth.items()},
        {k: collapse_balloon_like(v) for k, v in pred.items() if k in truth},
        iou_threshold=iou_threshold,
        classes=SCORED_CLASSES,
    )
    per_class = {}
    for cls in SCORED_CLASSES:
        m = report.per_class[cls]
        total = m.precision + m.recall
        per_class[cls] = {
            "precision": m.precision,
            "recall": m.recall,
            "f1": 2 * m.precision * m.recall / total if total else 0.0,
            "labelled": m.n_gt,
            "found": m.n_pred,
        }
    return {
        "classes": per_class,
        "mean_f1": sum(c["f1"] for c in per_class.values()) / len(per_class),
    }


def compare(truth: Mapping[str, Annotation], run_dir: Path, predictions_dir: Path) -> dict:
    """Score a Claude run and every available baseline on the pages the run covers."""
    claude = load_dir(run_dir, kind="predictions")
    pages = {name: ann for name, ann in truth.items() if name in claude}
    if not pages:
        return {"pages": 0, "rows": []}
    rows = [{"name": "Claude", **score(pages, claude)}]
    for name, folder in BASELINES.items():
        if (predictions_dir / folder).is_dir():
            baseline = load_dir(predictions_dir / folder, kind="predictions")
            rows.append({"name": name, **score(pages, baseline)})
    return {"pages": len(pages), "rows": rows}
