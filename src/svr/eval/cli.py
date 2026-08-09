"""svr-eval: compare a predictions directory against a labels directory."""

from __future__ import annotations

import argparse
from pathlib import Path

from svr.eval.metrics import evaluate
from svr.labels.schema import load_dir


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate detections against ground truth.")
    parser.add_argument("--gt", type=Path, required=True, help="Directory of LabelMe JSON files")
    parser.add_argument(
        "--pred",
        type=Path,
        required=True,
        help="Directory of prediction JSON files (svr native format)",
    )
    parser.add_argument(
        "--iou",
        type=float,
        nargs="+",
        default=[0.5, 0.75],
        help="IoU threshold(s) to report (default: 0.5 0.75)",
    )
    args = parser.parse_args(argv)

    gt = load_dir(args.gt, kind="labelme")
    pred = load_dir(args.pred, kind="predictions")
    if not gt:
        parser.error(f"no labelme JSON files under {args.gt}")

    # Restrict eval to images that appear in the GT — extra pred files
    # (chapter 1 has 59 pages, we labeled 10) would otherwise inflate FPs.
    pred = {k: v for k, v in pred.items() if k in gt}

    for iou in args.iou:
        report = evaluate(gt, pred, iou_threshold=iou)
        print(f"\n=== IoU >= {iou} ===")
        print(report.format())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
