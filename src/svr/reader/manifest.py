"""Build a reader manifest from a directory of prediction JSONs.

The manifest is what the static HTML reader consumes. Shape::

    {
      "chapter": "chapter-1",
      "pages_base": "pages",          # relative path from manifest to images dir
      "pages": [
        {
          "image": "001.webp",
          "width": 800, "height": 1200,
          "panels": [
            {
              "xyxy": [x1, y1, x2, y2],
              "texts": [
                {"cls": "speech_balloon", "xyxy": [...]}, ...
              ]
            },
            ...
          ]
        },
        ...
      ]
    }

Panels are pre-ordered right-to-left / top-to-bottom, and each panel's
text list is pre-ordered top-to-bottom. The reader can consume this
without any client-side sorting.
"""

from __future__ import annotations

import json
from pathlib import Path

from svr.labels.schema import Annotation, load_dir
from svr.reader.order import assign_texts_with_bridges, order_panels


def build_manifest(
    pred_dir: Path,
    pages_dir: Path,
    *,
    pages_base: str = "pages",
    chapter: str | None = None,
) -> dict:
    """Read a predictions dir and produce a reader manifest dict.

    Filler pages (title / index / credits) are auto-flagged from panel
    counts at the chapter boundaries — see :func:`detect_filler_pages`.

    Args:
        pred_dir: directory of prediction JSON files.
        pages_dir: directory of source page images (used to filter to pages
            that actually exist and preserve their basenames).
        pages_base: relative path the reader will use to fetch images.
        chapter: optional label to embed in the manifest.
    """
    preds = load_dir(pred_dir, kind="predictions")

    image_names_on_disk = {p.name for p in pages_dir.iterdir() if p.is_file()}
    ordered: list[tuple[str, Annotation]] = []
    for image_name in sorted(preds):
        if image_name not in image_names_on_disk:
            continue
        ordered.append((image_name, preds[image_name]))

    panel_counts = [
        sum(1 for b in ann.boxes if b.cls == "panel") for _, ann in ordered
    ]
    skip_pages = detect_filler_pages(panel_counts)

    pages: list[dict] = []
    for idx, (image_name, ann) in enumerate(ordered, start=1):
        entry = _page_entry(image_name, ann)
        if idx in skip_pages:
            entry["skip"] = True
        pages.append(entry)

    return {
        "chapter": chapter or pages_dir.name,
        "pages_base": pages_base,
        "pages": pages,
    }


def detect_filler_pages(panel_counts: list[int]) -> set[int]:
    """Heuristically flag likely front/back matter as 1-indexed page nums.

    Manga chapters typically bracket the story with low-panel pages:
    title / index / preview at the front, "to be continued" or credits at
    the back. Middle-of-chapter pages with few panels (splash pages) are
    almost never filler and should stay in the reading flow.

    Rules:
        * Front matter: contiguous run from page 1 while ``panels <= 2``,
          stop at first page with ``panels >= 3``.
        * Back matter: the final page only, if it has ``panels <= 2``.

    Deliberately conservative — one page of over/under-detection is fine
    and the caller can always override via an explicit ``skip_pages``.
    """
    filler: set[int] = set()
    for i, n in enumerate(panel_counts):
        if n <= 2:
            filler.add(i + 1)
        else:
            break
    if panel_counts and panel_counts[-1] <= 2:
        filler.add(len(panel_counts))
    return filler


def _page_entry(image_name: str, ann: Annotation) -> dict:
    panels = [b for b in ann.boxes if b.cls == "panel"]
    texts = [b for b in ann.boxes if b.cls != "panel" and b.cls != "character"]

    ordered_panels = order_panels(panels)
    per_panel_texts = assign_texts_with_bridges(ordered_panels, texts)

    panels_out: list[dict] = []
    for panel, texts_here in zip(ordered_panels, per_panel_texts, strict=True):
        text_entries: list[dict] = []
        for t, bridge_to in texts_here:
            entry: dict = {"cls": t.cls, "xyxy": [float(v) for v in t.xyxy]}
            if bridge_to is not None:
                entry["bridge_to"] = bridge_to
            text_entries.append(entry)
        panels_out.append(
            {
                "xyxy": [float(v) for v in panel.xyxy],
                "texts": text_entries,
            }
        )
    return {
        "image": image_name,
        "width": ann.width,
        "height": ann.height,
        "panels": panels_out,
        # Raw per-page detections, kept in a flat list so the reader's
        # debug overlay can colour-code by class. Score is preserved so
        # the overlay can dim low-confidence boxes.
        "boxes": [
            {"cls": b.cls, "xyxy": [float(v) for v in b.xyxy], "score": float(b.score)}
            for b in ann.boxes
        ],
    }


def write_manifest(manifest: dict, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest, indent=2))
    return path
