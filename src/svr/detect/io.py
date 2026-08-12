"""Prediction serialisation shared by every detector.

Both magi_v2 and magi_v3 write the exact same on-disk format — one JSON
per page keyed by image stem. Keeping the writer in one place means the
schema evolves in a single spot rather than drifting between detector
modules.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path

from svr.core.schema import Annotation


def annotation_to_json(ann: Annotation) -> dict:
    return {
        "image": ann.image,
        "width": ann.width,
        "height": ann.height,
        "flags": sorted(ann.flags),
        "boxes": [
            {"cls": b.cls, "xyxy": list(b.xyxy), "score": b.score} for b in ann.boxes
        ],
    }


def write_predictions(anns: Iterable[Annotation], out_dir: Path) -> list[Path]:
    """Write one ``{stem}.json`` per annotation into ``out_dir``.

    Creates the directory if missing. Returns the list of paths written,
    in the order the annotations were provided.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for ann in anns:
        dest = out_dir / f"{Path(ann.image).stem}.json"
        dest.write_text(json.dumps(annotation_to_json(ann), indent=2))
        written.append(dest)
    return written
