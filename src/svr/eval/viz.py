"""Overlay ground-truth + predictions on page images for eyeballing.

Green = GT, red = prediction. Class name is drawn above each box.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from svr.labels.schema import Annotation, load_dir

_GT_COLOR = (34, 197, 94)  # green
_PRED_COLOR = (239, 68, 68)  # red
_PAGE_EXTS = (".webp", ".jpg", ".jpeg", ".png")


def _font() -> ImageFont.ImageFont:
    for candidate in (
        "/System/Library/Fonts/Helvetica.ttc",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ):
        p = Path(candidate)
        if p.exists():
            return ImageFont.truetype(str(p), 14)
    return ImageFont.load_default()


def _draw_boxes(
    draw: ImageDraw.ImageDraw,
    ann: Annotation | None,
    color: tuple[int, int, int],
    label_prefix: str,
    font: ImageFont.ImageFont,
    y_offset: int,
) -> None:
    if ann is None:
        return
    for b in ann.boxes:
        x1, y1, x2, y2 = b.xyxy
        draw.rectangle((x1, y1, x2, y2), outline=color, width=2)
        tag = f"{label_prefix}{b.cls}"
        tx, ty = x1 + 2, y1 + y_offset
        # Small filled backdrop for readability.
        try:
            bbox = draw.textbbox((tx, ty), tag, font=font)
        except AttributeError:  # very old PIL
            bbox = (tx, ty, tx + 8 * len(tag), ty + 14)
        draw.rectangle(bbox, fill=color)
        draw.text((tx, ty), tag, fill=(255, 255, 255), font=font)


def _find_image(pages_dir: Path, name: str) -> Path | None:
    p = pages_dir / name
    if p.exists():
        return p
    stem = Path(name).stem
    for ext in _PAGE_EXTS:
        cand = pages_dir / f"{stem}{ext}"
        if cand.exists():
            return cand
    return None


def render_overlays(
    pages_dir: Path,
    gt: dict[str, Annotation],
    pred: dict[str, Annotation],
    out_dir: Path,
) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    font = _font()
    written: list[Path] = []
    for name in sorted(gt.keys() | pred.keys()):
        img_path = _find_image(pages_dir, name)
        if img_path is None:
            continue
        img = Image.open(img_path).convert("RGB")
        draw = ImageDraw.Draw(img)
        _draw_boxes(draw, gt.get(name), _GT_COLOR, "gt:", font, y_offset=2)
        _draw_boxes(draw, pred.get(name), _PRED_COLOR, "pr:", font, y_offset=16)
        dest = out_dir / f"{Path(name).stem}.jpg"
        img.save(dest, quality=88)
        written.append(dest)
    return written


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Render GT + prediction overlays.")
    parser.add_argument("--pages", type=Path, required=True, help="Page images directory")
    parser.add_argument("--gt", type=Path, required=True, help="LabelMe JSON directory")
    parser.add_argument("--pred", type=Path, required=True, help="Predictions JSON directory")
    parser.add_argument("--out", type=Path, required=True, help="Output directory for overlays")
    args = parser.parse_args(argv)

    gt = load_dir(args.gt, kind="labelme")
    pred = load_dir(args.pred, kind="predictions")
    pred = {k: v for k, v in pred.items() if k in gt}

    written = render_overlays(args.pages, gt, pred, args.out)
    print(f"wrote {len(written)} overlays -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
