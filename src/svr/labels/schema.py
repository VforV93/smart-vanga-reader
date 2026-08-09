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
        flags        frozenset[str]        (per-box flags, e.g. "bleed")

Everything else (polygons, source tool metadata, per-box IDs) is deliberately
excluded until a concrete use case appears.

Design notes on what is NOT a class:

    * panel_border / frame  — the panel box's outline is the border.
    * gutter                — derivable from the complement of panel boxes.
    * bleed                 — a per-box flag; a bleeding panel/balloon/sfx is
                              still that class, just crossing a border.
    * splash / double_spread — page-level flags, not detectable regions.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

CLASSES: tuple[str, ...] = (
    "panel",
    "speech_balloon",
    "thought_balloon",
    "narration_box",
    "sfx",
    "character",
)

CLASS_SET = frozenset(CLASSES)

# Flag vocabularies. Loaders silently drop unknown flag names so mistyped
# LabelMe checkboxes don't quietly become "features".
BOX_FLAGS: frozenset[str] = frozenset({"bleed"})
PAGE_FLAGS: frozenset[str] = frozenset({"splash", "double_spread"})


@dataclass(frozen=True)
class Box:
    cls: str
    xyxy: tuple[float, float, float, float]
    score: float = 1.0
    flags: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if self.cls not in CLASS_SET:
            raise ValueError(f"unknown class {self.cls!r}; expected one of {CLASSES}")
        x1, y1, x2, y2 = self.xyxy
        if not (x2 > x1 and y2 > y1):
            raise ValueError(f"invalid box {self.xyxy}: must be x2>x1 and y2>y1")
        if not 0.0 <= self.score <= 1.0:
            raise ValueError(f"score {self.score} out of [0, 1]")
        bad = self.flags - BOX_FLAGS
        if bad:
            raise ValueError(f"unknown box flag(s) {sorted(bad)}; expected {sorted(BOX_FLAGS)}")


@dataclass
class Annotation:
    image: str
    width: int
    height: int
    boxes: list[Box] = field(default_factory=list)
    flags: frozenset[str] = field(default_factory=frozenset)


def _true_flags(raw: object, allowed: frozenset[str]) -> frozenset[str]:
    """Extract flag names set to True from a LabelMe-style flags dict.

    Silently drops entries whose name isn't in ``allowed`` (typos, deprecated
    flags) so downstream code can trust the vocabulary.
    """
    if not isinstance(raw, dict):
        return frozenset()
    return frozenset(name for name, value in raw.items() if value and name in allowed)


def load_labelme(path: Path) -> Annotation:
    """Load a single LabelMe JSON file into our Annotation.

    LabelMe stores shapes with either "rectangle" (2 points) or "polygon"
    (N points). Polygons are collapsed to their axis-aligned bounding box.
    Shapes whose label is not in ``CLASSES`` are silently skipped.
    Per-shape ``flags`` and top-level ``flags`` are preserved, filtered to
    the known ``BOX_FLAGS`` / ``PAGE_FLAGS`` vocabularies.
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
        boxes.append(
            Box(
                cls=label,
                xyxy=(x1, y1, x2, y2),
                flags=_true_flags(shape.get("flags"), BOX_FLAGS),
            )
        )
    return Annotation(
        image=raw.get("imagePath", path.stem),
        width=int(raw["imageWidth"]),
        height=int(raw["imageHeight"]),
        boxes=boxes,
        flags=_true_flags(raw.get("flags"), PAGE_FLAGS),
    )


def load_predictions(path: Path) -> Annotation:
    """Load a prediction file in our native JSON format.

    Format::

        {"image": "003.jpg", "width": 1200, "height": 1800,
         "flags": ["splash"],       # optional, page-level
         "boxes": [
           {"cls": "panel", "xyxy": [x1,y1,x2,y2], "score": 0.9,
            "flags": ["bleed"]},    # optional, per-box
           ...
         ]}
    """
    raw = json.loads(path.read_text())
    boxes: list[Box] = []
    for b in raw.get("boxes", []):
        if b.get("cls") not in CLASS_SET:
            continue
        flags = frozenset(f for f in b.get("flags", []) if f in BOX_FLAGS)
        boxes.append(
            Box(
                cls=b["cls"],
                xyxy=tuple(b["xyxy"]),  # type: ignore[arg-type]
                score=float(b.get("score", 1.0)),
                flags=flags,
            )
        )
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
