"""Ground-truth + prediction schema.

We keep the internal representation deliberately small:

    Annotation:
        image        page filename (basename, e.g. "003.jpg")
        width/height page pixel size
        boxes        list[Box]
        flags        frozenset[str]  (page-level flags, e.g. "splash", "double_spread")

    Box:
        cls          one of CLASSES
        xyxy         (x1, y1, x2, y2) in absolute pixels
        score        confidence in [0, 1]  (1.0 for ground truth)

Design notes on what is NOT a class:

    * panel_border / frame  — the panel box's outline is the border.
    * gutter                — derivable from the complement of panel boxes.
    * bleed                 — derivable from geometry (an element bleeds iff
                              its box crosses a panel boundary or the page
                              edge). Computed post-hoc, never labeled by hand.
    * splash / double_spread — page-level flags, not detectable regions.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

CLASSES: tuple[str, ...] = (
    "panel",
    # Balloon-shape containers. Trace the outer bubble outline.
    "speech_balloon",
    "thought_balloon",
    "narration_box",
    # Tight bbox around the lettering itself. Used both inside a
    # balloon (co-labeled alongside the balloon shape when a bubble
    # contains distinct text blocks — e.g. a single balloon holding
    # two utterances) and standalone for text without any container
    # (chapter titles, untethered captions). Detectors that emit a
    # dual (region + tight) output — magi_v3 fine-tune — score their
    # tight output against this class.
    "text",
    "sfx",
    "character",
)

CLASS_SET = frozenset(CLASSES)

# All classes that carry text — used by the text-agnostic eval mode and
# by detectors that NMS across text-family outputs. Includes the flat
# ``text`` class so newer detectors' tight-text output participates in
# the same super-class collapse.
TEXT_CLASSES: frozenset[str] = frozenset(
    {"speech_balloon", "thought_balloon", "narration_box", "text", "sfx"}
)

# Text classes whose reading order is actually annotated / evaluated.
# Only utterance-containers participate — standalone ``text`` (titles,
# captions) and ``sfx`` don't have a meaningful reading position, and
# labelers don't annotate group_id/order on them. Detection metrics
# still consider them; only order eval skips.
ORDER_TEXT_CLASSES: frozenset[str] = frozenset(
    {"speech_balloon", "thought_balloon", "narration_box"}
)

# Eval-only pseudo-classes. Empty at the moment — ``text`` used to live
# here but was promoted to a canonical class once labelers started
# using it directly. Keeping the set + wiring for future one-way
# evaluator collapses (e.g. an eventual ``--character-any``).
_EVAL_PSEUDO_CLASSES: frozenset[str] = frozenset()
# Fine-tune-only pseudo-classes. Produced by svr.finetune.prepare.*
# when converting third-party datasets whose taxonomies don't map cleanly
# to CLASSES: "balloon" is a container region (from MS92 masks), "face"
# is Manga109's face-vs-body split we preserve as extra supervision.
# "tail" is emitted by base magi_v3 (speech-bubble tail) — retained so
# base-mode predictions can round-trip through our schema even though
# our downstream doesn't act on it yet.
_FINETUNE_PSEUDO_CLASSES: frozenset[str] = frozenset({"balloon", "face", "tail"})
_VALID_BOX_CLASSES: frozenset[str] = (
    CLASS_SET | _EVAL_PSEUDO_CLASSES | _FINETUNE_PSEUDO_CLASSES
)

# Page-level flags are the only thing labelers tick manually. Loaders
# silently drop unknown flag names so mistyped checkboxes don't become
# "features".
PAGE_FLAGS: frozenset[str] = frozenset({"splash", "double_spread"})


@dataclass(frozen=True)
class Box:
    cls: str
    xyxy: tuple[float, float, float, float]
    score: float = 1.0
    # Optional reading-order annotations (ground truth only).
    #   panel_group: for panels, the panel's own index (1..P); for text boxes,
    #                the index of the panel that contains them.
    #   order:       reading position of this box within its group. For panels
    #                the group is the whole page; for texts the group is their
    #                containing panel.
    # Predictions leave both None — the eval derives them via
    # svr.core.order.{order_page_panels, assign_texts_to_panels}.
    panel_group: int | None = None
    order: int | None = None

    def __post_init__(self) -> None:
        if self.cls not in _VALID_BOX_CLASSES:
            raise ValueError(f"unknown class {self.cls!r}; expected one of {CLASSES}")
        x1, y1, x2, y2 = self.xyxy
        if not (x2 > x1 and y2 > y1):
            raise ValueError(f"invalid box {self.xyxy}: must be x2>x1 and y2>y1")
        if not 0.0 <= self.score <= 1.0:
            raise ValueError(f"score {self.score} out of [0, 1]")


@dataclass
class Annotation:
    image: str
    width: int
    height: int
    boxes: list[Box] = field(default_factory=list)
    flags: frozenset[str] = field(default_factory=frozenset)


def _true_page_flags(raw: object) -> frozenset[str]:
    """Extract True keys from a LabelMe-style top-level flags dict."""
    if not isinstance(raw, dict):
        return frozenset()
    return frozenset(name for name, value in raw.items() if value and name in PAGE_FLAGS)


def load_labelme(path: Path) -> Annotation:
    """Load a single LabelMe JSON file into our Annotation.

    LabelMe stores shapes with either "rectangle" (2 points) or "polygon"
    (N points). Polygons are collapsed to their axis-aligned bounding box.
    Shapes whose label is not in ``CLASSES`` are silently skipped.
    Top-level ``flags`` are preserved (filtered to ``PAGE_FLAGS``).

    Reading-order annotations (optional) are read from labelme's built-in
    fields:

    * ``group_id`` — for a panel shape, the panel's reading position on
      the page (1..P). For a text shape (speech_balloon/thought_balloon/
      narration_box/sfx), the index of the panel that contains it.
    * ``description`` — for a text shape only, the reading position of
      this text within its panel (integer string like ``"1"``, ``"2"``).

    Shapes without these fields simply get ``panel_group=None`` /
    ``order=None`` and are ignored by the order evaluator.
    """
    raw = json.loads(path.read_text())
    boxes: list[Box] = []
    for shape in raw.get("shapes", []):
        label = shape.get("label")
        if label not in CLASS_SET:
            continue
        points = shape.get("points", [])
        if not points:
            continue
        xs = [float(p[0]) for p in points]
        ys = [float(p[1]) for p in points]
        x1, x2 = min(xs), max(xs)
        y1, y2 = min(ys), max(ys)
        if x2 <= x1 or y2 <= y1:
            continue

        group_id = shape.get("group_id")
        group_id = int(group_id) if isinstance(group_id, int) else None
        if label == "panel":
            panel_group = group_id
            order = group_id
        elif label in TEXT_CLASSES:
            panel_group = group_id
            desc = shape.get("description", "")
            try:
                order = int(desc) if isinstance(desc, str) and desc.strip() else None
            except ValueError:
                order = None
        else:
            panel_group = None
            order = None
        boxes.append(
            Box(
                cls=label,
                xyxy=(x1, y1, x2, y2),
                panel_group=panel_group,
                order=order,
            )
        )
    # LabelMe stores imagePath relative to the JSON file's directory, so
    # when --output points somewhere other than the image dir the value can
    # look like "../../raw/foo/003.webp". Normalize to basename so eval
    # matching against predictions (keyed by filename) just works.
    image_path = raw.get("imagePath", path.stem)
    return Annotation(
        image=Path(image_path).name,
        width=int(raw["imageWidth"]),
        height=int(raw["imageHeight"]),
        boxes=boxes,
        flags=_true_page_flags(raw.get("flags")),
    )


def load_predictions(path: Path) -> Annotation:
    """Load a prediction file in our native JSON format.

    Format::

        {"image": "003.jpg", "width": 1200, "height": 1800,
         "flags": ["splash"],       # optional, page-level
         "boxes": [
           {"cls": "panel", "xyxy": [x1,y1,x2,y2], "score": 0.9},
           ...
         ]}
    """
    raw = json.loads(path.read_text())
    # Accept both canonical CLASSES and the pseudo-classes used by newer
    # detectors (magi_v3's ``text``/``balloon``/``face`` and base magiv3's
    # ``tail``). Dropping them here would silently zero-out large chunks
    # of the prediction distribution.
    boxes = [
        Box(
            cls=b["cls"],
            xyxy=tuple(b["xyxy"]),  # type: ignore[arg-type]
            score=float(b.get("score", 1.0)),
        )
        for b in raw.get("boxes", [])
        if b.get("cls") in _VALID_BOX_CLASSES
    ]
    page_flags = frozenset(f for f in raw.get("flags", []) if f in PAGE_FLAGS)
    return Annotation(
        image=raw["image"],
        width=int(raw["width"]),
        height=int(raw["height"]),
        boxes=boxes,
        flags=page_flags,
    )


def load_dir(path: Path, kind: str) -> dict[str, Annotation]:
    """Load every ``*.json`` in ``path`` into a dict keyed by image basename.

    ``kind`` is either ``"labelme"`` or ``"predictions"``.
    """
    loader = {"labelme": load_labelme, "predictions": load_predictions}[kind]
    out: dict[str, Annotation] = {}
    for p in sorted(path.glob("*.json")):
        ann = loader(p)
        out[ann.image] = ann
    return out
