"""Ground-truth + prediction schema.

We keep the internal representation deliberately small:

    Annotation:
        image        page filename (basename, e.g. "003.jpg")
        width/height page pixel size
        boxes        list[Box]

    Box:
        cls          one of CLASSES
        xyxy         (x1, y1, x2, y2) in absolute pixels
        score        confidence in [0, 1]  (1.0 for ground truth)

Everything else (polygons, source tool metadata, per-box IDs) is deliberately
excluded until a concrete use case appears.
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
)

CLASS_SET = frozenset(CLASSES)


@dataclass(frozen=True)
class Box:
    cls: str
    xyxy: tuple[float, float, float, float]
    score: float = 1.0

    def __post_init__(self) -> None:
        if self.cls not in CLASS_SET:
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


def load_labelme(path: Path) -> Annotation:
    """Load a single LabelMe JSON file into our Annotation.

    LabelMe stores shapes with either "rectangle" (2 points) or "polygon"
    (N points). Polygons are collapsed to their axis-aligned bounding box.
    Shapes whose label is not in ``CLASSES`` are silently skipped.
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
        boxes.append(Box(cls=label, xyxy=(x1, y1, x2, y2)))
    return Annotation(
        image=raw.get("imagePath", path.stem),
        width=int(raw["imageWidth"]),
        height=int(raw["imageHeight"]),
        boxes=boxes,
    )


def load_predictions(path: Path) -> Annotation:
    """Load a prediction file in our native JSON format.

    Format::

        {"image": "003.jpg", "width": 1200, "height": 1800,
         "boxes": [{"cls": "panel", "xyxy": [x1,y1,x2,y2], "score": 0.9}, ...]}
    """
    raw = json.loads(path.read_text())
    boxes = [
        Box(
            cls=b["cls"],
            xyxy=tuple(b["xyxy"]),  # type: ignore[arg-type]
            score=float(b.get("score", 1.0)),
        )
        for b in raw.get("boxes", [])
        if b.get("cls") in CLASS_SET
    ]
    return Annotation(
        image=raw["image"],
        width=int(raw["width"]),
        height=int(raw["height"]),
        boxes=boxes,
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
