"""Build a reader manifest from a directory of prediction JSONs.

The manifest is what the static HTML reader consumes. Shape::

    {
      "chapter": "chapter-1",
      "pages_base": "pages",          # relative path from manifest to images dir
      "complete": true,               # false while pages are still being detected
      "batch_size": 5,                # pages per detection batch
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

**Partial manifests.** The page list is driven by the caller's ordered
``pages`` list, not by ``pred_dir``. A page the detector has not reached
yet is still emitted — real dimensions, no panels or boxes — and flagged
``"pending": true``. That is what lets the reader open a chapter after
the *first* batch of pages is detected instead of after the last: it
knows the chapter's true length immediately, renders what is ready, and
holds a placeholder in the right position for what is not. ``complete``
is false while any pending page remains, which is the reader's signal to
keep re-fetching.

Taking a list rather than a directory is what lets a manifest exist for
pages that no longer sit on any disk: under the upload flow the pages'
names and dimensions arrive with the submission, while the images
themselves are transient. Callers that do have a directory (the
``svr-reader`` CLI, the worker's scratch) derive the list with
:func:`pages_from_dir`.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from svr.core.geometry import containment
from svr.core.order import assign_texts_with_bridges, order_page_panels
from svr.core.schema import Annotation, Box, load_dir

# Image extensions treated as chapter pages. Shared with the worker's
# pipeline so the page list it hands the detector and the page list this
# module builds the manifest from can never disagree.
PAGE_SUFFIXES = frozenset({".webp", ".jpg", ".jpeg", ".png"})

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


@dataclass(frozen=True)
class PageSpec:
    """One page of a chapter: image name and pixel dimensions.

    Everything :func:`build_manifest` needs to know about a page that
    has no predictions yet. Dimensions come from whoever has seen the
    image — the client that submitted it, or :func:`pages_from_dir`.
    """

    name: str
    width: int
    height: int


def pages_from_dir(pages_dir: Path) -> list[PageSpec]:
    """Derive the ordered page list from a directory of images.

    Filename order, page suffixes only; dimensions are read from image
    headers, not decoded. This is the adapter for callers that still
    hold the pages on disk — the ``svr-reader`` CLI and the worker's
    scratch directory.
    """
    specs: list[PageSpec] = []
    for p in sorted(pages_dir.iterdir()):
        if not (p.is_file() and p.suffix.lower() in PAGE_SUFFIXES):
            continue
        with Image.open(p) as im:
            width, height = im.size
        specs.append(PageSpec(name=p.name, width=width, height=height))
    return specs


def build_manifest(
    pred_dir: Path,
    pages: Sequence[PageSpec],
    *,
    pages_base: str = "pages",
    chapter: str | None = None,
    batch_size: int | None = None,
) -> dict:
    """Read a predictions dir and produce a reader manifest dict.

    Every entry in ``pages`` becomes a page entry, in the order given.
    Pages that ``pred_dir`` has no predictions for yet are emitted as
    pending placeholders (see the module docstring), so calling this
    repeatedly as batches land yields a manifest that grows in place
    without ever changing its length or page order.

    Filler pages (title / index / credits) are auto-flagged from panel
    counts at the chapter boundaries — see :func:`detect_filler_pages`.

    Args:
        pred_dir: directory of prediction JSON files.
        pages: the chapter's pages in reading order. Drives the page
            list and supplies dimensions for pending entries.
        pages_base: relative path the reader will use to fetch images.
        chapter: optional label to embed in the manifest.
        batch_size: pages per detection batch, reported so the reader can
            render batch progress. ``None`` means the whole chapter was
            detected in one go — the ``svr-reader build`` CLI path, where
            detection has already finished by the time we get here.
    """
    preds = load_dir(pred_dir, kind="predictions") if pred_dir.is_dir() else {}

    image_names = [spec.name for spec in pages]
    detected = [(name, preds[name]) for name in image_names if name in preds]
    complete = len(detected) == len(image_names)

    # Only the detected prefix has panel counts to reason about, and the
    # back-matter rule needs the real last page — which we don't have
    # until every batch has landed.
    panel_counts = [
        sum(1 for b in ann.boxes if b.cls == "panel") for _, ann in detected
    ]
    skip_pages = detect_filler_pages(panel_counts, closed=complete)

    entries: list[dict] = []
    detected_idx = 0
    for spec in pages:
        ann = preds.get(spec.name)
        if ann is None:
            entries.append(_pending_entry(spec))
            continue
        detected_idx += 1
        entry = _page_entry(spec.name, ann)
        if detected_idx in skip_pages:
            entry["skip"] = True
        entries.append(entry)

    return {
        "chapter": chapter or "chapter",
        "pages_base": pages_base,
        "complete": complete,
        "batch_size": max(1, batch_size or len(image_names)),
        "pages": entries,
    }


def detect_filler_pages(panel_counts: list[int], *, closed: bool = True) -> set[int]:
    """Heuristically flag likely front/back matter as 1-indexed page nums.

    Manga chapters typically bracket the story with low-panel pages:
    title / index / preview at the front, "to be continued" or credits at
    the back. Middle-of-chapter pages with few panels (splash pages) are
    almost never filler and should stay in the reading flow.

    Rules:
        * Front matter: contiguous run from page 1 while ``panels <= 2``,
          stop at first page with ``panels >= 3``.
        * Back matter: the final page only, if it has ``panels <= 2``.

    ``closed`` says whether ``panel_counts`` covers the whole chapter.
    A partially-detected chapter passes ``closed=False``, which suppresses
    the back-matter rule: its last known page is merely the last one
    detected so far, and flagging it as credits would drop a real page
    out of the reading flow until the next batch corrected it.

    Deliberately conservative — one page of over/under-detection is fine
    and the caller can always override via an explicit ``skip_pages``.
    """
    filler: set[int] = set()
    for i, n in enumerate(panel_counts):
        if n <= 2:
            filler.add(i + 1)
        else:
            break
    if closed and panel_counts and panel_counts[-1] <= 2:
        filler.add(len(panel_counts))
    return filler


def reveal_boxes(boxes: list[Box]) -> list[Box]:
    """Pick the boxes the reader uncovers one at a time, in click order.

    One entry per utterance. A balloon shell is dropped when a ``text``
    box sits inside it — the tight lettering box is the better cover, and
    keeping both would make the reader ask for two clicks to read one
    bubble. Detectors that emit shells only (magi_v2) keep their shells;
    detectors that emit both (magi_v2_ultra) resolve to the tight boxes.

    Order is not assigned here — :func:`svr.core.order.order_page_panels` and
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


def _pending_entry(spec: PageSpec) -> dict:
    """A page the detector hasn't reached yet.

    Carries real dimensions — supplied by the caller's page list —
    because the reader needs them to lay out the placeholder at the right
    aspect ratio, and because the entry must become a normal page entry
    on the next rebuild without the layout shifting.
    """
    return {
        "image": spec.name,
        "width": spec.width,
        "height": spec.height,
        "panels": [],
        "boxes": [],
        "pending": True,
    }


def _page_entry(image_name: str, ann: Annotation) -> dict:
    panels = [b for b in ann.boxes if b.cls == "panel"]

    ordered_panels = order_page_panels(panels, ann.width, ann.height)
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
