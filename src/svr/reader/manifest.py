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
                {"cls": "text", "xyxy": [...]}, ...
              ]
            },
            ...
          ],
          "boxes": [
            {"cls": "face", "xyxy": [...], "score": 0.9, "reveal": false}, ...
          ]
        },
        ...
      ]
    }

Two kinds of geometry come out of here, and the split is the whole point:

* **Ordered** — ``panels`` (right-to-left / top-to-bottom) and, inside
  each, ``texts`` (reading order). These are the only things the reader
  steps through, so ``texts`` holds *reveal units* only: one entry per
  utterance the reader uncovers on a click. See :func:`reveal_boxes`.
* **Unordered** — everything else the detector saw (characters, faces,
  tails, sfx, balloon shells whose lettering was detected separately).
  These have no reading position; they live in the flat ``boxes`` list
  and the reader draws them as static, per-class-toggleable overlays.

``boxes`` carries *every* raw detection, with ``reveal`` marking the ones
that also appear in a panel's ``texts``, so the reader can render the
unordered remainder as ``[b for b in boxes if not b["reveal"]]`` without
re-deriving anything.
"""

from __future__ import annotations

import json
from pathlib import Path

from svr.core.geometry import containment
from svr.core.order import assign_texts_with_bridges, order_panels
from svr.core.schema import Annotation, Box, load_dir

# Classes that can carry a discrete utterance the reader reveals one at a
# time. ``sfx`` is deliberately absent: onomatopoeia is painted into the
# art and has no reading position, so it renders as a static overlay.
REVEAL_CLASSES = frozenset({"speech_balloon", "thought_balloon", "narration_box", "text"})

# Balloon shells. When a detector emits both the shell and a tight box
# around the lettering inside it, the lettering is the reveal unit and
# the shell drops out (covering the shell would hide the bubble art too).
_BALLOON_CLASSES = frozenset({"speech_balloon", "thought_balloon", "narration_box"})

# How much of a ``text`` box must sit inside a balloon before we treat the
# balloon as "already spoken for". Loose enough to survive lettering that
# pokes past a tight balloon fit, tight enough that a caption merely
# adjacent to a bubble doesn't consume it.
_NESTED_TEXT_CONTAINMENT = 0.7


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


def reveal_boxes(boxes: list[Box]) -> list[Box]:
    """Pick the boxes the reader uncovers one at a time, in click order.

    One entry per utterance. A balloon shell is dropped when a ``text``
    box sits inside it — the tight lettering box is the better cover, and
    keeping both would make the reader ask for two clicks to read one
    bubble. Detectors that emit shells only (magi_v2) keep their shells;
    detectors that emit both (magi_v2_ultra) resolve to the tight boxes.

    Order is not assigned here — :func:`svr.core.order.order_panels` and
    friends do that once the boxes are bucketed per panel.
    """
    candidates = [b for b in boxes if b.cls in REVEAL_CLASSES]
    texts = [b for b in candidates if b.cls == "text"]
    filled = {
        id(shell)
        for shell in candidates
        if shell.cls in _BALLOON_CLASSES
        and any(containment(t.xyxy, shell.xyxy) >= _NESTED_TEXT_CONTAINMENT for t in texts)
    }
    return [b for b in candidates if id(b) not in filled]


def _page_entry(image_name: str, ann: Annotation) -> dict:
    panels = [b for b in ann.boxes if b.cls == "panel"]

    ordered_panels = order_panels(panels)
    per_panel_texts = assign_texts_with_bridges(ordered_panels, reveal_boxes(ann.boxes))
    # A reveal candidate that landed in no panel (too little overlap with
    # any of them) is not revealable, so it stays an unordered overlay
    # rather than vanishing from the page entirely.
    revealed_ids = {id(t) for bucket in per_panel_texts for t, _ in bucket}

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
        # Every raw detection, flat and colour-codeable by class. ``reveal``
        # marks the ones that also appear in a panel's ``texts``; the rest
        # are the unordered overlays. Score is preserved so the reader can
        # label low-confidence boxes in debug mode.
        "boxes": [
            {
                "cls": b.cls,
                "xyxy": [float(v) for v in b.xyxy],
                "score": float(b.score),
                "reveal": id(b) in revealed_ids,
            }
            for b in ann.boxes
        ],
    }


def write_manifest(manifest: dict, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(manifest, indent=2))
    return path
