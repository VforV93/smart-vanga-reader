"""Curate a flat pseudo-label corpus for training.

Reads a corpus written by ``generate_magi_v3_pseudolabels.py`` (flat
``labels/*.json`` + ``images/*``) and emits a filtered view under a
new root, symlinking through to the originals so the raw corpus stays
intact. Two filters:

* ``--exclude-series`` — drop pages whose stem starts with any of these
  series slugs (matches ``<slug>__chapter-N__NNN``). Use when a series
  breaks a modelling assumption — webtoons (Solo Leveling) don't have
  traditional panels, for instance, and letting the DETR panel head
  train on them confuses the class.
* ``--min-boxes`` — drop pages with fewer than N total pseudo-boxes.
  Kills near-empty pages (title cards, colophons, chapter splash pages)
  that would otherwise contribute mostly no-object queries to the loss.

The output layout matches the input, so the trainer consumes it via
``svr-finetune train-magiv2 --data-root <out>`` unchanged.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--src", type=Path, required=True,
                        help="Source corpus root (contains labels/ + images/).")
    parser.add_argument("--out", type=Path, required=True,
                        help="Destination root — writes labels/ + images/ symlinks.")
    parser.add_argument("--exclude-series", nargs="+", default=[],
                        help="Series slugs to drop entirely (matches the leading "
                             "'<slug>__' on the label stem).")
    parser.add_argument("--min-boxes", type=int, default=2,
                        help="Drop pages with fewer than this many pseudo-boxes.")
    args = parser.parse_args()

    src_labels = args.src / "labels"
    src_images = args.src / "images"
    if not src_labels.is_dir() or not src_images.is_dir():
        raise SystemExit(f"expected labels/ + images/ under {args.src}")

    out_labels = args.out / "labels"
    out_images = args.out / "images"
    out_labels.mkdir(parents=True, exist_ok=True)
    out_images.mkdir(parents=True, exist_ok=True)

    excluded_slugs = tuple(f"{s}__" for s in args.exclude_series)

    total = 0
    kept = 0
    dropped_series: Counter[str] = Counter()
    dropped_min_boxes = 0
    kept_series: Counter[str] = Counter()
    kept_class: Counter[str] = Counter()

    for label_path in sorted(src_labels.glob("*.json")):
        total += 1
        stem = label_path.stem
        slug = stem.split("__", 1)[0]

        if excluded_slugs and stem.startswith(excluded_slugs):
            dropped_series[slug] += 1
            continue

        payload = json.loads(label_path.read_text())
        boxes = payload.get("boxes", [])
        if len(boxes) < args.min_boxes:
            dropped_min_boxes += 1
            continue

        # Resolve corresponding image. The pseudo-label generator writes
        # ``payload["image"]`` = ``<stem>.<ext>`` (jpg/webp/png) — trust
        # that instead of guessing extensions.
        image_name = payload["image"]
        src_image = src_images / image_name
        if not src_image.exists():
            # Symlinks can dangle if the underlying series dir was moved;
            # just skip rather than half-populating the curated view.
            continue

        # Symlink the label JSON too (not copy) — future re-generation of
        # the source corpus flows through automatically.
        dst_label = out_labels / label_path.name
        if not dst_label.exists() and not dst_label.is_symlink():
            dst_label.symlink_to(label_path.resolve())
        dst_image = out_images / image_name
        if not dst_image.exists() and not dst_image.is_symlink():
            dst_image.symlink_to(src_image.resolve())

        kept += 1
        kept_series[slug] += 1
        for b in boxes:
            kept_class[b["cls"]] += 1

    print(f"total scanned:            {total}")
    print(f"kept:                     {kept}")
    print(f"dropped (excluded series): {sum(dropped_series.values())} "
          f"({dict(dropped_series)})")
    print(f"dropped (< {args.min_boxes} boxes):     {dropped_min_boxes}")
    print()
    print("kept pages by series:")
    for slug, n in kept_series.most_common():
        print(f"  {slug:<20s} {n:>4d}")
    print()
    print("kept boxes by class:")
    for cls, n in kept_class.most_common():
        print(f"  {cls:<12s} {n:>5d}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
