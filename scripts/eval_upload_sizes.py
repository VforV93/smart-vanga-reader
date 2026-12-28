"""How well does a magi_v2_ultra checkpoint hold up on whatever people upload?

Every held-out page is re-made as a different upload, then detected exactly as the
worker does it. The detector resizes each image to about 800x1333 first, so what
changes here is what survives that: a small upload arrives blurred, while a
double page or a long strip would leave each page fewer pixels if the detector did not
take it in parts.

Pages are the validation split the first checkpoint was trained with, rebuilt from its
``training_config.json``, plus any ``--extra-set``. Checkpoints compared with it must
share that split, or some have trained on the test pages.

    python scripts/eval_upload_sizes.py \\
        --weights previous=models/finetune/<run>/final --weights new=models/finetune/<run>/final \\
        --extra-set mha data/labels/mha/chapter-1-reviewed data/raw/mha/chapter-1 \\
        --out /tmp/upload-sizes
"""

from __future__ import annotations

import argparse
import csv
import json
import tempfile
from collections.abc import Callable
from pathlib import Path

from PIL import Image

from svr.core.schema import Annotation, Box, load_predictions
from svr.detect.magi_v2_ultra import MagiV2UltraPredictor
from svr.eval.collapse import collapse_balloon_like
from svr.eval.metrics import evaluate
from svr.finetune.train.magiv2_dataset import (
    CorpusSpec,
    MagiV2UltraDataConfig,
    load_samples,
    train_val_split,
)

CLASSES = ("panel", "text", "balloon")
APP_THRESHOLD = 0.3

Page = tuple[Image.Image, list[Box]]


def resize(page: Page, height: int) -> Page:
    image, boxes = page
    scale = height / image.height
    size = (max(1, round(image.width * scale)), height)
    return image.resize(size, Image.Resampling.LANCZOS), [_move(b, scale, 0, 0) for b in boxes]


def join(pages: list[Page], *, vertical: bool) -> Page:
    """One image out of several pages, all brought to the first one's width or height."""
    first = pages[0][0]
    scaled = []
    for image, boxes in pages:
        scale = first.width / image.width if vertical else first.height / image.height
        scaled.append(resize((image, boxes), round(image.height * scale)))
    width = first.width if vertical else sum(i.width for i, _ in scaled)
    height = sum(i.height for i, _ in scaled) if vertical else first.height
    sheet, placed, at = Image.new("RGB", (width, height), "white"), [], 0
    for image, boxes in scaled:
        dx, dy = (0, at) if vertical else (at, 0)
        sheet.paste(image, (dx, dy))
        placed += [_move(b, 1.0, dx, dy) for b in boxes]
        at += image.height if vertical else image.width
    return sheet, placed


def _move(box: Box, scale: float, dx: float, dy: float) -> Box:
    x1, y1, x2, y2 = box.xyxy
    xyxy = (x1 * scale + dx, y1 * scale + dy, x2 * scale + dx, y2 * scale + dy)
    return Box(cls=box.cls, xyxy=xyxy, score=box.score)


# Name -> (pages per upload, how to make it, saved as JPEG at this quality or None for PNG).
Upload = tuple[int, Callable[[list[Page]], Page], int | None]
UPLOADS: dict[str, Upload] = {
    "height 400": (1, lambda p: resize(p[0], 400), None),
    "height 600": (1, lambda p: resize(p[0], 600), None),
    "height 800": (1, lambda p: resize(p[0], 800), None),
    "height 1000": (1, lambda p: resize(p[0], 1000), None),
    "original": (1, lambda p: p[0], None),
    "height 2400": (1, lambda p: resize(p[0], 2400), None),
    "height 800, poor JPEG": (1, lambda p: resize(p[0], 800), 25),
    "double page": (2, lambda p: join(p, vertical=False), None),
    "strip of 3 pages": (3, lambda p: join(p, vertical=True), None),
}


def validation_pages(weights: Path) -> dict[str, list[tuple[Path, Annotation]]]:
    config = json.loads((weights / "training_config.json").read_text())
    # A model must be scored on every page, so what a corpus left unlabelled is irrelevant
    # here; but its overlays decide which pages exist, and so the split.
    corpora = [
        CorpusSpec(
            data_root=Path(c["data_root"]),
            ms92_root=c["ms92_root"] and Path(c["ms92_root"]),
            tail_overlay_root=c["tail_overlay_root"] and Path(c["tail_overlay_root"]),
            unlabelled_classes=tuple(c.get("unlabelled_classes", ())),
        )
        for c in config["data"]["corpora"]
    ]
    samples = load_samples(MagiV2UltraDataConfig(corpora))
    _, val = train_val_split(samples, config["train"]["val_fraction"], config["train"]["seed"])
    sets: dict[str, list[tuple[Path, Annotation]]] = {}
    for s in val:
        path = s["image_path"]
        boxes = [Box(cls=b["cls"], xyxy=tuple(b["xyxy"])) for b in s["boxes"]]
        truth = Annotation(path.name, s["width"], s["height"], boxes)
        sets.setdefault(path.parent.parent.name, []).append((path, truth))
    return sets


def extra_pages(labels: Path, pages: Path) -> list[tuple[Path, Annotation]]:
    images = {p.stem: p for p in pages.iterdir()}
    return [(images[p.stem], load_predictions(p)) for p in sorted(labels.glob("*.json"))]


def make_uploads(
    pages: list[tuple[Path, Annotation]], upload: Upload, folder: Path
) -> dict[str, Annotation]:
    """Write the uploads into ``folder`` and return their true boxes by file name."""
    count, make, quality = upload
    if count > 1:  # wide scans are double pages already
        pages = [(p, a) for p, a in pages if a.height > a.width]
    truth = {}
    for start in range(0, len(pages) - count + 1, count):
        group = pages[start : start + count]
        image, boxes = make([(Image.open(p).convert("RGB"), a.boxes) for p, a in group])
        name = f"{start:05d}.{'png' if quality is None else 'jpg'}"
        options = {"compress_level": 1} if quality is None else {"quality": quality}
        image.save(folder / name, **options)
        truth[name] = Annotation(name, image.width, image.height, boxes)
    return truth


def score(truth: dict[str, Annotation], found: dict[str, Annotation]) -> dict[str, float]:
    gt = {k: collapse_balloon_like(a) for k, a in truth.items()}
    pred = {k: collapse_balloon_like(a) for k, a in found.items()}
    confident = {
        k: Annotation(
            a.image, a.width, a.height, [b for b in a.boxes if b.score >= APP_THRESHOLD]
        )
        for k, a in pred.items()
    }
    loose = evaluate(gt, pred, iou_threshold=0.5, classes=CLASSES).per_class
    tight = evaluate(gt, pred, iou_threshold=0.75, classes=CLASSES).per_class
    app = evaluate(gt, confident, iou_threshold=0.5, classes=CLASSES).per_class
    row = {}
    for cls in CLASSES:
        row[f"{cls} AP50"] = loose[cls].ap
        row[f"{cls} AP75"] = tight[cls].ap
        row[f"{cls} found"] = app[cls].recall
        row[f"{cls} correct"] = app[cls].precision
    return row


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--weights", action="append", required=True, metavar="NAME=DIR")
    parser.add_argument(
        "--extra-set", action="append", nargs=3, default=[], metavar=("NAME", "LABELS", "PAGES")
    )
    parser.add_argument("--device", default="auto")
    parser.add_argument("--out", type=Path, required=True, help="Folder for results.csv.")
    args = parser.parse_args()

    weights = {name: Path(path) for name, path in (w.split("=", 1) for w in args.weights)}
    sets = validation_pages(next(iter(weights.values())))
    for name, labels, pages in args.extra_set:
        sets[name] = extra_pages(Path(labels), Path(pages))
    models = {
        name: MagiV2UltraPredictor(path, device=args.device, score_threshold=0.01)
        for name, path in weights.items()
    }

    rows = []
    for set_name, pages in sets.items():
        for upload_name, upload in UPLOADS.items():
            with tempfile.TemporaryDirectory() as folder:
                truth = make_uploads(pages, upload, Path(folder))
                if not truth:
                    continue
                for model_name, model in models.items():
                    found = model.predict_pages([Path(folder) / name for name in truth])
                    scores = score(truth, {a.image: a for a in found})
                    row = {"set": set_name, "upload": upload_name, "model": model_name}
                    rows.append(row | {"images": len(truth)} | scores)
                    shown = "  ".join(f"{k}={v:.3f}" for k, v in scores.items())
                    print(f"{set_name} | {upload_name} | {model_name} | {shown}", flush=True)

    args.out.mkdir(parents=True, exist_ok=True)
    with (args.out / "results.csv").open("w", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    print(f"wrote {args.out / 'results.csv'}")


if __name__ == "__main__":
    main()
