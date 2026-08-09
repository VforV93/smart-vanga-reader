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

    args = parser.parse_args(argv)

    pages = _collect_pages(args.pages)
    if not pages:
        parser.error(f"no page images in {args.pages} (looked for {_PAGE_GLOBS})")
    print(f"detecting on {len(pages)} pages -> {args.out}")

    if args.model == "magi_v2":
        from svr.detect.magi_v2 import MagiV2Predictor, write_predictions

        predictor = MagiV2Predictor(device=args.device)
        anns = predictor.predict_pages(pages)
        written = write_predictions(anns, args.out)
        total_boxes = sum(len(a.boxes) for a in anns)
        print(f"wrote {len(written)} files, {total_boxes} boxes")
        return 0

    parser.error(f"unknown model {args.model!r}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
