"""Box-count distribution over the merged Manga109-s + MS92 corpus.

One-off: informs ``num_queries`` for the magi_v2_ultra fine-tune.

Rule of thumb: set ``num_queries`` to ~2× the p99 box count so the
Hungarian matcher always has spare queries but the decoder stays lean.
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from statistics import mean

# 7-class fine-tune target set. Anything else is dropped (matches what
# the trainer's dataset filter will do). ``tail`` isn't in either
# corpus's static labels but will land via pseudo-labels — included
# here so if a tail-overlay dir is passed we count it too.
_TARGET_CLASSES = {
    "panel", "text", "character", "tail", "face", "balloon", "sfx",
}


def _load_boxes(label_path: Path) -> list[dict]:
    payload = json.loads(label_path.read_text())
    return payload.get("boxes", [])


def _index(labels_dir: Path) -> dict[str, list[dict]]:
    """Map ``<Book>__<NNN>`` stem -> list of raw box dicts."""
    out: dict[str, list[dict]] = {}
    for p in labels_dir.glob("*.json"):
        out[p.stem] = _load_boxes(p)
    return out


def _percentiles(values: list[int], qs: list[float]) -> dict[float, int]:
    if not values:
        return {q: 0 for q in qs}
    s = sorted(values)
    out: dict[float, int] = {}
    for q in qs:
        i = min(len(s) - 1, max(0, int(round(q * (len(s) - 1)))))
        out[q] = s[i]
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--manga109", type=Path,
        default=Path("data/finetune/manga109s"),
        help="Root of the manga109s prep output (contains labels/).",
    )
    parser.add_argument(
        "--ms92", type=Path,
        default=Path("data/finetune/ms92"),
        help="Root of the ms92 prep output (contains labels/).",
    )
    parser.add_argument(
        "--tail-overlay", type=Path, default=None,
        help="Optional pseudo-tail overlay dir (contains labels/).",
    )
    args = parser.parse_args()

    manga_labels = args.manga109 / "labels"
    ms92_labels = args.ms92 / "labels"
    if not manga_labels.is_dir():
        raise SystemExit(f"missing {manga_labels}")

    manga_idx = _index(manga_labels)
    ms92_idx = _index(ms92_labels) if ms92_labels.is_dir() else {}
    tail_idx = _index(args.tail_overlay / "labels") if args.tail_overlay else {}

    total_pages = 0
    pages_with_boxes = 0
    class_counter: Counter[str] = Counter()
    per_page_totals: list[int] = []
    per_page_by_class: dict[str, list[int]] = {c: [] for c in _TARGET_CLASSES}

    all_stems = set(manga_idx) | set(ms92_idx) | set(tail_idx)
    for stem in all_stems:
        boxes: list[dict] = []
        boxes.extend(manga_idx.get(stem, []))
        boxes.extend(ms92_idx.get(stem, []))
        boxes.extend(tail_idx.get(stem, []))
        boxes = [b for b in boxes if b.get("cls") in _TARGET_CLASSES]

        total_pages += 1
        if not boxes:
            per_page_totals.append(0)
            for c in _TARGET_CLASSES:
                per_page_by_class[c].append(0)
            continue

        pages_with_boxes += 1
        per_page_totals.append(len(boxes))
        page_counter: Counter[str] = Counter(b["cls"] for b in boxes)
        for c in _TARGET_CLASSES:
            per_page_by_class[c].append(page_counter.get(c, 0))
        class_counter.update(page_counter)

    qs = [0.5, 0.9, 0.95, 0.99, 0.999, 1.0]
    total_pctiles = _percentiles(per_page_totals, qs)

    print(f"pages scanned          : {total_pages}")
    print(f"pages with target boxes: {pages_with_boxes}")
    print(f"total boxes            : {sum(class_counter.values())}")
    print()
    print("per-class totals (across the corpus):")
    for cls in sorted(_TARGET_CLASSES):
        n = class_counter[cls]
        pages_present = sum(1 for v in per_page_by_class[cls] if v > 0)
        print(
            f"  {cls:10s} {n:>8d} boxes across {pages_present:>5d} pages"
            f" (mean/page={mean(per_page_by_class[cls]):.2f})"
        )
    print()
    print("box-count distribution per page (all target classes combined):")
    for q, v in total_pctiles.items():
        label = "max" if q == 1.0 else f"p{int(q * 100 if q < 1 else q * 1000)}"
        print(f"  {label:>6s} = {v}")

    p99 = total_pctiles[0.99]
    print()
    print(f"recommended num_queries ≈ 2× p99 = {2 * p99} (bump to next round number)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
