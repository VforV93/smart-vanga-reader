"""Per-class score-threshold calibration for a magi_v2_ultra checkpoint.

Motivation: DETR classifier scores aren't equally well-calibrated across
classes. Rare classes like ``sfx`` / ``tail`` tend to peak at lower
scores than dominant ``panel``, so a single global cutoff either
under-recalls the tail of the distribution or lets low-quality boxes
through on the head. Sweeping the threshold on a val slice and picking
the per-class F1-maximiser fixes this.

Recipe:

1. Reproduce the trainer's Manga109-s + MS92 val split (2 %, seed=0).
2. Run the predictor with a very low base cutoff (0.02) and no NMS —
   we want every candidate box so the sweep sees the full score
   distribution.
3. Match preds vs GT at IoU ≥ 0.5 (same convention as the trainer's
   det-eval).
4. For each SVR canonical class present in GT, sweep
   ``score`` ∈ [0.05, 0.95] step 0.05 and pick the argmax F1.
5. Write ``<weights_dir>/calibration.json``. The predictor
   auto-discovers this file on load.

Notes:

* ``tail`` supervision on the val slice is either absent or self-
  distilled (leaky). By default we drop ``tail`` from calibration and
  leave its threshold untouched.
* We report per-class before/after so it's obvious whether calibration
  actually helped.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from svr.core.geometry import iou
from svr.core.schema import Annotation, Box
from svr.detect.magi_v2_ultra import _CLASS_REMAP, MagiV2UltraPredictor
from svr.finetune.train.magiv2_dataset import (
    CorpusSpec,
    MagiV2UltraDataConfig,
    load_samples,
    train_val_split,
)

# Sweep grid — coarse enough to be fast, fine enough for detection F1
# to peak on a plateau rather than a single spike. Adjust via --step
# if you need more resolution.
_DEFAULT_STEP = 0.05
_DEFAULT_LOW = 0.05
_DEFAULT_HIGH = 0.95
_MATCH_IOU = 0.5

# The predictor's SVR class names we can calibrate. Exclude ``tail``
# because our only tail supervision is Magi-v2 self-distillation, which
# makes threshold search leaky. Users can add it back with --include-tail.
_SVR_TARGETS: tuple[str, ...] = (
    "panel", "text", "character", "face", "speech_balloon", "sfx",
)


def _annotation_from_prep(sample: dict) -> Annotation:
    """Rehydrate a load_samples() dict into a proper ``Annotation``.

    Apply the predictor's ``_CLASS_REMAP`` on the way in so GT class names
    match what the predictor emits. Without this, MS92-supplied
    ``balloon`` GT boxes never match the predictor's ``speech_balloon``
    output and calibration silently reports "no GT" for that class.
    Also strips classes the predictor can't emit (nothing in remap ->
    dropped) so the sweep doesn't spuriously credit unmatched GT.
    """
    boxes: list[Box] = []
    for b in sample["boxes"]:
        raw = b["cls"]
        cls = _CLASS_REMAP.get(raw, raw)
        if cls not in _CLASS_REMAP.values():
            continue
        boxes.append(Box(cls=cls, xyxy=tuple(b["xyxy"]), score=float(b.get("score", 1.0))))
    return Annotation(
        image=sample["image_path"].name,
        width=sample["width"],
        height=sample["height"],
        boxes=boxes,
    )


def _match_per_class(
    gt_boxes: list[Box],
    pred_boxes: list[Box],
    cls: str,
    iou_threshold: float = _MATCH_IOU,
) -> tuple[list[tuple[float, bool]], int]:
    """Greedy score-sorted matching for one class on one image.

    Returns ``(scored, n_gt)`` where ``scored`` is a list of
    ``(score, is_true_positive)`` for every predicted box of class ``cls``,
    and ``n_gt`` is the number of GT boxes of that class on this image.
    Predictions that never match a GT above ``iou_threshold`` are marked
    ``is_true_positive=False`` (FP).

    Same greedy convention as :func:`svr.eval.metrics._match_image`, but
    kept local so we don't pull in the full ``evaluate`` pipeline for
    every sweep step.
    """
    gts = [b for b in gt_boxes if b.cls == cls]
    preds = sorted((b for b in pred_boxes if b.cls == cls), key=lambda b: -b.score)
    matched = [False] * len(gts)
    scored: list[tuple[float, bool]] = []
    for p in preds:
        best_j = -1
        best_iou = iou_threshold
        for j, g in enumerate(gts):
            if matched[j]:
                continue
            i = iou(p.xyxy, g.xyxy)
            if i >= best_iou:
                best_iou = i
                best_j = j
        if best_j >= 0:
            matched[best_j] = True
            scored.append((p.score, True))
        else:
            scored.append((p.score, False))
    return scored, len(gts)


def _sweep_class(
    scored: list[tuple[float, bool]],
    n_gt: int,
    thresholds: list[float],
) -> list[dict]:
    """For each candidate threshold, compute precision/recall/F1.

    Runs in O(n_preds log n_preds + n_preds * n_thresh); the score-
    sorted structure lets us reuse cumulative counts if we care, but
    this is fast enough on ~10 k predictions × 19 thresholds.
    """
    scored_sorted = sorted(scored, key=lambda s: -s[0])
    rows = []
    for t in thresholds:
        tp = 0
        fp = 0
        for score, is_tp in scored_sorted:
            if score < t:
                break  # score-sorted → the rest are also below t
            if is_tp:
                tp += 1
            else:
                fp += 1
        precision = tp / (tp + fp) if (tp + fp) > 0 else 0.0
        recall = tp / n_gt if n_gt > 0 else 0.0
        f1 = 2 * precision * recall / (precision + recall) if (precision + recall) > 0 else 0.0
        rows.append({
            "threshold": round(t, 3),
            "tp": tp,
            "fp": fp,
            "precision": precision,
            "recall": recall,
            "f1": f1,
        })
    return rows


def _thresholds_grid(low: float, high: float, step: float) -> list[float]:
    """Inclusive on both ends, with float-arithmetic rounding safety."""
    out: list[float] = []
    v = low
    while v <= high + 1e-9:
        out.append(round(v, 3))
        v += step
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--weights-dir", type=Path, required=True,
                        help="HF save dir for magi_v2_ultra (contains model.safetensors).")
    parser.add_argument("--data-root", type=Path, default=Path("data/finetune/manga109s"))
    parser.add_argument("--ms92-root", type=Path, default=Path("data/finetune/ms92"))
    parser.add_argument("--val-fraction", type=float, default=0.02)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--device", default="cuda")
    parser.add_argument("--limit-val", type=int, default=None,
                        help="Cap the val slice (smoke test).")
    parser.add_argument("--step", type=float, default=_DEFAULT_STEP)
    parser.add_argument("--low", type=float, default=_DEFAULT_LOW)
    parser.add_argument("--high", type=float, default=_DEFAULT_HIGH)
    parser.add_argument("--base-cutoff", type=float, default=0.02,
                        help="Score floor for the predictor's initial sweep. "
                             "Should sit below --low so every candidate makes "
                             "it into the F1 search.")
    parser.add_argument("--include-tail", action="store_true",
                        help="Calibrate ``tail`` too. Default skips it because "
                             "the only tail supervision is Magi-v2 self-distillation.")
    parser.add_argument("--out", type=Path, default=None,
                        help="Where to write calibration.json. Default: "
                             "<weights_dir>/calibration.json.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Print picks but don't write the JSON.")
    args = parser.parse_args()

    # ── val slice ──────────────────────────────────────────────────────
    cfg = MagiV2UltraDataConfig(
        corpora=[CorpusSpec(data_root=args.data_root, ms92_root=args.ms92_root)],
        seed=args.seed,
    )
    samples = load_samples(cfg)
    _train, val = train_val_split(samples, args.val_fraction, args.seed)
    if args.limit_val is not None:
        val = val[: args.limit_val]
    gt_by_name: dict[str, Annotation] = {}
    val_paths = []
    for s in val:
        ann = _annotation_from_prep(s)
        gt_by_name[ann.image] = ann
        val_paths.append(s["image_path"])
    print(f"[data] val slice: {len(val_paths)} pages")

    # ── predictions ────────────────────────────────────────────────────
    predictor = MagiV2UltraPredictor(
        weights_dir=args.weights_dir,
        device=args.device,
        score_threshold=args.base_cutoff,   # keep everything
        nms_iou=None,                       # don't dedupe pre-calibration
        # Empty path opts out of auto-discovery — otherwise we'd re-apply
        # the calibration we're about to overwrite.
        calibration_file=Path("__no_calibration_autoload__"),
    )
    print(f"[model] loading {args.weights_dir}")
    predictor._ensure_loaded()

    print(f"[predict] running at score>= {args.base_cutoff}")
    pred_anns = predictor.predict_pages(val_paths)
    pred_by_name = {a.image: a for a in pred_anns}

    # ── sweep ──────────────────────────────────────────────────────────
    targets = list(_SVR_TARGETS)
    if args.include_tail:
        targets.append("tail")
    thresholds = _thresholds_grid(args.low, args.high, args.step)

    picks: dict[str, dict] = {}
    print()
    print(
        f"{'class':<16s} | {'best T':>7s} | {'precision':>9s} | "
        f"{'recall':>7s} | {'F1':>6s} | {'n_gt':>5s}"
    )
    print("-" * 68)
    for cls in targets:
        # Aggregate (score, is_tp) across every image + count total GT.
        all_scored: list[tuple[float, bool]] = []
        total_gt = 0
        for name, gt in gt_by_name.items():
            pred = pred_by_name.get(name, Annotation(image=name, width=0, height=0))
            scored, n_gt = _match_per_class(gt.boxes, pred.boxes, cls)
            all_scored.extend(scored)
            total_gt += n_gt
        if total_gt == 0:
            print(f"{cls:<16s} | (no GT in val — skipping)")
            continue

        rows = _sweep_class(all_scored, total_gt, thresholds)
        best = max(rows, key=lambda r: r["f1"])
        picks[cls] = {
            "threshold": best["threshold"],
            "f1": best["f1"],
            "precision": best["precision"],
            "recall": best["recall"],
            "n_gt": total_gt,
        }
        print(
            f"{cls:<16s} | {best['threshold']:>7.2f} | {best['precision']:>9.3f} | "
            f"{best['recall']:>7.3f} | {best['f1']:>6.3f} | {total_gt:>5d}"
        )

    # ── write ──────────────────────────────────────────────────────────
    out_path = args.out or (args.weights_dir / "calibration.json")
    payload = {
        "score_thresholds": {cls: p["threshold"] for cls, p in picks.items()},
        "metadata": {
            "calibrated_on": (
                f"manga109-s val (n={len(val_paths)}, seed={args.seed}, "
                f"val_fraction={args.val_fraction})"
            ),
            "metric": "f1",
            "match_iou": _MATCH_IOU,
            "sweep": {"low": args.low, "high": args.high, "step": args.step},
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "per_class_stats": picks,
        },
    }
    if args.dry_run:
        print("\n[dry-run] would write:")
        print(json.dumps(payload, indent=2))
    else:
        out_path.write_text(json.dumps(payload, indent=2))
        print(f"\nwrote {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
