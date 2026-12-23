"""Correct the hand labels with Claude's help, without letting Claude decide anything.

Claude's boxes that no label accounts for become suggestions. The user accepts, rejects
or reclassifies each one and can draw what both missed. The result is a separate copy of
the labels, so the originals are never written to.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from svr.core.geometry import iou
from svr.core.schema import Annotation, Box
from svr.eval.collapse import collapse_balloon_like

SAME_BOX_IOU = 0.5
# A few pixels halve the overlap of two boxes this small, so a loosely drawn tail would
# come back as a second one.
_SAME_TAIL_IOU = 0.1
# Lettering is the one place where the same box plausibly has the wrong class. Other
# overlaps are two real things: a close-up face nearly fills its character box.
_LETTERING = frozenset({"text", "sfx"})


@dataclass(frozen=True)
class Suggestion:
    index: int  # position in Claude's list of boxes
    box: Box
    replaces: int | None  # position of the label it would reclassify, if any


def suggest(labels: Annotation, found: Annotation, rejected: Sequence[Box]) -> list[Suggestion]:
    """Claude's boxes that match no label of the same class and were not rejected before."""
    ours = collapse_balloon_like(labels).boxes
    theirs = collapse_balloon_like(found).boxes

    pairs = sorted(
        (
            (iou(a.xyxy, b.xyxy), i, j)
            for i, a in enumerate(theirs)
            for j, b in enumerate(ours)
            if a.cls == b.cls
        ),
        key=lambda pair: -pair[0],
    )
    matched_theirs: set[int] = set()
    matched_ours: set[int] = set()
    for overlap, i, j in pairs:
        same = _SAME_TAIL_IOU if theirs[i].cls == "tail" else SAME_BOX_IOU
        if overlap >= same and i not in matched_theirs and j not in matched_ours:
            matched_theirs.add(i)
            matched_ours.add(j)

    suggestions = []
    for i, box in enumerate(theirs):
        if i in matched_theirs or any(
            r.cls == box.cls and iou(r.xyxy, box.xyxy) >= SAME_BOX_IOU for r in rejected
        ):
            continue
        replaces = None
        if box.cls in _LETTERING:
            for j, label in enumerate(ours):
                if (
                    j not in matched_ours
                    and label.cls in _LETTERING
                    and iou(label.xyxy, box.xyxy) >= SAME_BOX_IOU
                ):
                    replaces = j
                    matched_ours.add(j)
                    break
        suggestions.append(Suggestion(i, box, replaces))
    return suggestions
