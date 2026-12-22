"""MS92/MangaSegmentation → balloon-region overlay JSONs.

MS92 is standard COCO-style: one JSON per book under ``jsons/<Book>.json``
with ``images[]``, ``categories[]``, and ``annotations[]`` where each
annotation carries both an RLE ``segmentation`` and a precomputed
``bbox: [x, y, w, h]``. We use the bbox directly — mask decoding is
only useful if we ever move to instance segmentation.

MS92 covers 43 of Manga109's 109 books. The 6-class taxonomy overlaps
almost entirely with what Manga109-s already gives us natively:

    frame / text / face / body / onomatopoeia   -> already emitted by manga109s.py
    balloon                                     -> only MS92 has this

So this loader emits **only** balloon boxes, meant to be merged with
the Manga109-s output at training time (same book+page keying). Keeps
the annotation sources single-writer per class.

Category id -> our class:

    5 (balloon) -> "balloon"    (finetune pseudo-class)
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from svr.core.schema import Annotation, Box

_BALLOON_CATEGORY_ID = 5


@dataclass
class MS92Config:
    root: Path                      # MS92 checkout (contains jsons/)
    out: Path                       # destination for per-page JSONs
    books: list[str] | None = None  # None = every jsons/*.json
    manga109_out: Path | None = None
    # If provided, only emit pages whose <BookName>__<idx>.json exists
    # under <manga109_out>/labels/ — keeps the balloon overlay perfectly
    # aligned with what the Manga109-s prep actually produced. Useful
    # when you passed --limit-pages-per-book upstream.


def _write_json(payload: dict, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps(payload, indent=2))


def prepare(cfg: MS92Config) -> dict[str, int]:
    jsons_dir = cfg.root / "jsons"
    if not jsons_dir.is_dir():
        raise FileNotFoundError(f"MS92 jsons/ not found under {cfg.root}")

    labels_out = cfg.out / "labels"
    labels_out.mkdir(parents=True, exist_ok=True)

    manga109_labels = (
        (cfg.manga109_out / "labels") if cfg.manga109_out else None
    )

    all_book_files = sorted(jsons_dir.glob("*.json"))
    if cfg.books:
        wanted = set(cfg.books)
        all_book_files = [p for p in all_book_files if p.stem in wanted]

    counts = {"books": 0, "pages": 0, "balloons": 0, "skipped_no_upstream": 0}

    for book_json in all_book_files:
        book = book_json.stem
        data = json.loads(book_json.read_text())

        # Fast lookup: image_id -> {file_name, width, height}
        img_by_id = {img["id"]: img for img in data.get("images", [])}
        # Group balloons by image_id
        balloons_by_img: dict[int, list[Box]] = {}
        for ann in data.get("annotations", []):
            if ann.get("category_id") != _BALLOON_CATEGORY_ID:
                continue
            x, y, w, h = ann["bbox"]
            if w < 1 or h < 1:
                continue
            balloons_by_img.setdefault(ann["image_id"], []).append(
                Box(cls="balloon", xyxy=(float(x), float(y), float(x + w), float(y + h)))
            )

        counts["books"] += 1
        for img_id, boxes in balloons_by_img.items():
            img = img_by_id.get(img_id)
            if img is None:
                continue
            # file_name looks like "ARMS/000.jpg"
            file_name = img["file_name"]
            page_stem = Path(file_name).stem  # "000"
            try:
                page_idx = int(page_stem)
            except ValueError:
                continue

            svr_stem = f"{book}__{page_idx:03d}"
            if (
                manga109_labels is not None
                and not (manga109_labels / f"{svr_stem}.json").exists()
            ):
                counts["skipped_no_upstream"] += 1
                continue

            image_ext = Path(file_name).suffix.lower() or ".jpg"
            payload = {
                "image": f"{svr_stem}{image_ext}",
                "width": int(img["width"]),
                "height": int(img["height"]),
                "flags": [],
                "boxes": [
                    {"cls": b.cls, "xyxy": list(b.xyxy), "score": b.score}
                    for b in boxes
                ],
            }
            _write_json(payload, labels_out / f"{svr_stem}.json")
            counts["pages"] += 1
            counts["balloons"] += len(boxes)

    return counts


# Ensure Annotation is importable so callers using `from ... import Annotation` still work.
__all__ = ["MS92Config", "prepare", "Annotation"]
