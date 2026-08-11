"""svr-eval: compare a predictions directory against a labels directory."""

from __future__ import annotations

import argparse
from pathlib import Path

from dataclasses import replace

from svr.eval.metrics import evaluate
from svr.eval.order_metrics import evaluate_order
from svr.labels.schema import TEXT_CLASSES, Annotation, Box, load_dir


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
    parser.add_argument(
        "--text-any",
        action="store_true",
        help=(
            "Merge text sub-classes (speech_balloon/thought_balloon/narration_box/sfx) "
            "into a single 'text' super-class before matching. Isolates raw text-region "
            "detection quality from the balloon-type classification problem."
        ),
    )
    parser.add_argument(
        "--balloon-any",
        action="store_true",
        help=(
            "Merge balloon-shape classes (speech_balloon/thought_balloon/narration_box) "
            "plus magi_v3's 'balloon' region output into a single 'balloon' super-class. "
            "Since MHA-style ground truth annotates the full balloon shape (not just the "
            "text inside), this scores balloon-region detection directly and is the fair "
            "comparison for magi_v3's 'balloon' output vs magi_v2_pp's speech_balloon. "
            "SFX is excluded — sfx text isn't inside a balloon."
        ),
    )
    parser.add_argument(
        "--order",
        action="store_true",
        help=(
            "Also score reading-order predictions. Reads panel/text ordering from "
            "labelme's group_id (panel index; text→containing panel) and description "
            "(text position within panel). Requires the ordering annotations to be "
            "present in the GT — pages without them are skipped for this section."
        ),
    )
    parser.add_argument(
        "--order-iou",
        type=float,
        default=0.5,
        help="IoU threshold used to match GT/pred boxes for order eval (default: 0.5).",
    )
    args = parser.parse_args(argv)

    gt = load_dir(args.gt, kind="labelme")
    pred = load_dir(args.pred, kind="predictions")
    if not gt:
        parser.error(f"no labelme JSON files under {args.gt}")

    # Restrict eval to images that appear in the GT — extra pred files
    # (chapter 1 has 59 pages, we labeled 10) would otherwise inflate FPs.
    pred = {k: v for k, v in pred.items() if k in gt}

    if args.text_any and args.balloon_any:
        parser.error("--text-any and --balloon-any are mutually exclusive views")
    if args.text_any:
        gt = {k: _collapse_text(v) for k, v in gt.items()}
        pred = {k: _collapse_text(v) for k, v in pred.items()}
        classes = ("panel", "text", "character")
    elif args.balloon_any:
        gt = {k: _collapse_balloon(v) for k, v in gt.items()}
        pred = {k: _collapse_balloon(v) for k, v in pred.items()}
        classes = ("panel", "balloon", "character")
    else:
        classes = None

    for iou in args.iou:
        kwargs = {"iou_threshold": iou}
        if classes is not None:
            kwargs["classes"] = classes
        report = evaluate(gt, pred, **kwargs)
        view = "  (text-any)" if args.text_any else "  (balloon-any)" if args.balloon_any else ""
        header = f"IoU >= {iou}{view}"
        print(f"\n=== {header} ===")
        print(report.format(only=classes))

    if args.order:
        order_report = evaluate_order(gt, pred, iou_threshold=args.order_iou)
        print(f"\n=== reading order (match IoU >= {args.order_iou}) ===")
        print(order_report.format())
    return 0


# For --text-any, merge every class that names a text-carrying region
# into the "text" super-class. This includes:
# * TEXT_CLASSES        — GT-side sub-typing (speech/thought/narration/sfx)
# * "balloon"           — magi_v3 finetune's container-region output
# * "text"              — a no-op that keeps the pseudo-class-native
#                         detector outputs (already "text") flowing through
# The alternative — leaving balloon/text pseudos untouched — hides them
# from the scored super-class because the eval only iterates known classes.
_TEXT_ANY_MERGE: frozenset[str] = TEXT_CLASSES | frozenset({"balloon", "text"})


def _collapse_text(ann: Annotation) -> Annotation:
    """Rewrite every text-carrying box to a single ``text`` super-class."""
    new_boxes = [
        replace(b, cls="text") if b.cls in _TEXT_ANY_MERGE else b for b in ann.boxes
    ]
    return replace(ann, boxes=new_boxes)


# For --balloon-any, merge every class that names a balloon *shape* into
# "balloon". Excludes ``sfx`` (onomatopoeia isn't a balloon) and ``text``
# (magi_v3's tight text bbox — should stay separate from balloon regions).
# ``balloon`` itself is included as a no-op so magi_v3-native predictions
# pass through cleanly.
_BALLOON_ANY_MERGE: frozenset[str] = frozenset(
    {"speech_balloon", "thought_balloon", "narration_box", "balloon"}
)


def _collapse_balloon(ann: Annotation) -> Annotation:
    """Rewrite every balloon-shape box to a single ``balloon`` super-class."""
    new_boxes = [
        replace(b, cls="balloon") if b.cls in _BALLOON_ANY_MERGE else b for b in ann.boxes
    ]
    return replace(ann, boxes=new_boxes)


if __name__ == "__main__":
    raise SystemExit(main())
