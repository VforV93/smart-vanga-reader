"""svr-detect: run a detector on a directory of page images."""

from __future__ import annotations

import argparse
from pathlib import Path

_PAGE_GLOBS = ("*.webp", "*.jpg", "*.jpeg", "*.png")


def _collect_pages(pages_dir: Path) -> list[Path]:
    files: list[Path] = []
    for g in _PAGE_GLOBS:
        files.extend(pages_dir.glob(g))
    return sorted(files)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run a detector on manga pages.")
    sub = parser.add_subparsers(dest="model", required=True)

    p_magi = sub.add_parser("magi_v2", help="Magi v2 (ragavsachdeva/magiv2)")
    p_magi.add_argument("--pages", type=Path, required=True, help="Directory of page images")
    p_magi.add_argument("--out", type=Path, required=True, help="Output directory for JSON")
    p_magi.add_argument(
        "--device", default="auto", choices=["auto", "cuda", "mps", "cpu"],
    )
    p_magi.add_argument(
        "--character-nms-iou", type=float, default=None,
        help="If set, apply per-class NMS to character boxes at this IoU (e.g., 0.4).",
    )
    p_magi.add_argument(
        "--text-nms-iou", type=float, default=None,
        help="If set, apply per-class NMS to text-class boxes at this IoU (e.g., 0.4).",
    )
    p_magi.add_argument(
        "--text-containment-suppression", type=float, default=None,
        help=(
            "If set, drop the larger of two same-class text boxes when the "
            "smaller is contained in it by at least this fraction of its own "
            "area (e.g., 0.8). Catches nested duplicate detections."
        ),
    )
    p_magi.add_argument(
        "--expand-balloons", action="store_true",
        help="Expand each essential-text box outward to the enclosing balloon region.",
    )
    p_magi.add_argument(
        "--reclassify-balloons", action="store_true",
        help=(
            "After --expand-balloons, reclassify each balloon by shape into "
            "narration_box / thought_balloon / speech_balloon. Implies --expand-balloons."
        ),
    )
    p_magi.add_argument(
        "--upsample", type=float, default=1.0,
        help=(
            "Resize pages by this factor before running Magi (e.g., 2.0). "
            "Boxes are rescaled back to original coordinates. Higher values "
            "may recover small text but increase inference time."
        ),
    )

    p_ultra = sub.add_parser(
        "magi_v2_ultra",
        help="Fine-tuned magi_v2_ultra (HF ConditionalDETR, 7 classes incl. face/balloon/sfx).",
    )
    p_ultra.add_argument("--pages", type=Path, required=True, help="Directory of page images")
    p_ultra.add_argument("--out", type=Path, required=True, help="Output directory for JSON")
    p_ultra.add_argument(
        "--weights", type=Path, required=True,
        help="HF save directory written by `svr-finetune train-magiv2` "
             "(e.g. models/finetune/magi-v2-ultra-v1/final).",
    )
    p_ultra.add_argument("--device", default="auto", choices=["auto", "cuda", "mps", "cpu"])
    p_ultra.add_argument(
        "--score-threshold", type=float, default=0.3,
        help="Drop boxes below this DETR classification score before emitting.",
    )

    p_magi3 = sub.add_parser(
        "magi_v3",
        help="Magi v3 (ragavsachdeva/magiv3), optionally with our LoRA adapter.",
    )
    p_magi3.add_argument("--pages", type=Path, required=True, help="Directory of page images")
    p_magi3.add_argument("--out", type=Path, required=True, help="Output directory for JSON")
    p_magi3.add_argument(
        "--adapter", type=Path, default=None,
        help=(
            "LoRA adapter directory written by `svr-finetune train` "
            "(e.g. models/finetune/magiv3-svr-v1/final/language_model). "
            "If omitted, runs stock magiv3 with its native prompt "
            "(panel/text/character/tail) instead of our extended taxonomy."
        ),
    )
    p_magi3.add_argument(
        "--device", default="auto", choices=["auto", "cuda", "mps", "cpu"],
    )
    p_magi3.add_argument(
        "--dtype", default="auto", choices=["auto", "fp16", "bf16", "fp32"],
    )
    p_magi3.add_argument(
        "--num-beams", type=int, default=3,
        help="Beam width for greedy-with-beams decoding (magiv3's default).",
    )
    p_magi3.add_argument(
        "--text-in-balloon-suppression", type=float, default=0.0,
        help=(
            "Compatibility op for legacy single-labeled GT. Adapter mode "
            "only. Drops a `text` box when at least this fraction of its "
            "area lies inside a `balloon`. Default 0 (disabled) — with "
            "the current MHA dual-label GT (text + balloon annotated "
            "separately), enabling this destroys legitimate text "
            "detections. Only turn on (~0.8) for datasets that label "
            "the balloon region only."
        ),
    )
    p_magi3.add_argument(
        "--nms-iou", type=float, default=None,
        help=(
            "Per-class NMS IoU threshold applied to every non-panel class "
            "(text/balloon/sfx/character/face). Purely within-class — "
            "never compares text vs balloon or face vs character. "
            "Panels use --panel-nms-iou instead."
        ),
    )
    p_magi3.add_argument(
        "--panel-nms-iou", type=float, default=0.85,
        help=(
            "IoU threshold for deduping true duplicate panel predictions "
            "without merging legitimate adjacent panels. Default 0.85 — "
            "adjacent panels rarely exceed 0.2 IoU with a neighbor, so "
            "0.85 targets only near-duplicates. Set to 1.0 to disable."
        ),
    )

    args = parser.parse_args(argv)
    if args.model == "magi_v2" and args.reclassify_balloons:
        args.expand_balloons = True

    pages = _collect_pages(args.pages)
    if not pages:
        parser.error(f"no page images in {args.pages} (looked for {_PAGE_GLOBS})")
    print(f"detecting on {len(pages)} pages -> {args.out}")

    if args.model == "magi_v2":
        from svr.detect.io import write_predictions
        from svr.detect.magi_v2 import MagiV2Predictor

        predictor = MagiV2Predictor(
            device=args.device,
            character_nms_iou=args.character_nms_iou,
            text_nms_iou=args.text_nms_iou,
            text_containment_suppression=args.text_containment_suppression,
            expand_balloons=args.expand_balloons,
            reclassify_balloons=args.reclassify_balloons,
            upsample=args.upsample,
        )
        anns = predictor.predict_pages(pages)
        written = write_predictions(anns, args.out)
        total_boxes = sum(len(a.boxes) for a in anns)
        print(f"wrote {len(written)} files, {total_boxes} boxes")
        return 0

    if args.model == "magi_v2_ultra":
        from svr.detect.io import write_predictions
        from svr.detect.magi_v2_ultra import MagiV2UltraPredictor

        predictor = MagiV2UltraPredictor(
            weights_dir=args.weights,
            device=args.device,
            score_threshold=args.score_threshold,
        )
        anns = predictor.predict_pages(pages)
        written = write_predictions(anns, args.out)
        total_boxes = sum(len(a.boxes) for a in anns)
        print(f"wrote {len(written)} files, {total_boxes} boxes")
        return 0

    if args.model == "magi_v3":
        from svr.detect.io import write_predictions
        from svr.detect.magi_v3 import MagiV3Predictor

        predictor = MagiV3Predictor(
            adapter_dir=args.adapter,
            device=args.device,
            dtype=args.dtype,
            num_beams=args.num_beams,
            text_in_balloon_suppression=args.text_in_balloon_suppression,
            nms_iou=args.nms_iou,
            panel_nms_iou=args.panel_nms_iou,
        )
        anns = predictor.predict_pages(pages)
        written = write_predictions(anns, args.out)
        total_boxes = sum(len(a.boxes) for a in anns)
        print(f"wrote {len(written)} files, {total_boxes} boxes")
        return 0

    parser.error(f"unknown model {args.model!r}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
