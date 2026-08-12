"""Super-class collapses used by the ``--text-any`` / ``--balloon-any`` eval views.

Two views isolate different questions from the balloon-type
classification problem:

* :func:`collapse_text_like` merges every text-carrying region (both
  balloon shapes and magi_v3's tight ``text`` / container ``balloon``
  outputs) into a single ``text`` class. Useful for scoring "did the
  detector find the text at all?".
* :func:`collapse_balloon_like` merges balloon shapes and magi_v3's
  ``balloon`` region output into ``balloon``. ``sfx`` and the tight
  ``text`` class stay separate — sfx isn't inside a balloon and text is
  a different physical thing.

Both are pure Annotation → Annotation transforms; they don't touch
disk. Used from :mod:`svr.eval.cli` (``svr-eval`` command) and from
:mod:`svr.eval.detection_eval` (training hook).
"""

from __future__ import annotations

from dataclasses import replace

from svr.core.schema import TEXT_CLASSES, Annotation

# For --text-any, merge every class that names a text-carrying region
# into the "text" super-class. This includes:
# * TEXT_CLASSES        — GT-side sub-typing (speech/thought/narration/sfx)
# * "balloon"           — magi_v3 finetune's container-region output
# * "text"              — a no-op that keeps the pseudo-class-native
#                         detector outputs (already "text") flowing through
# The alternative — leaving balloon/text pseudos untouched — hides them
# from the scored super-class because the eval only iterates known classes.
_TEXT_ANY_MERGE: frozenset[str] = TEXT_CLASSES | frozenset({"balloon", "text"})

# For --balloon-any, merge every class that names a balloon *shape* into
# "balloon". Excludes ``sfx`` (onomatopoeia isn't a balloon) and ``text``
# (magi_v3's tight text bbox — should stay separate from balloon regions).
# ``balloon`` itself is included as a no-op so magi_v3-native predictions
# pass through cleanly.
_BALLOON_ANY_MERGE: frozenset[str] = frozenset(
    {"speech_balloon", "thought_balloon", "narration_box", "balloon"}
)


def collapse_text_like(ann: Annotation) -> Annotation:
    """Rewrite every text-carrying box to a single ``text`` super-class."""
    new_boxes = [
        replace(b, cls="text") if b.cls in _TEXT_ANY_MERGE else b for b in ann.boxes
    ]
    return replace(ann, boxes=new_boxes)


def collapse_balloon_like(ann: Annotation) -> Annotation:
    """Rewrite every balloon-shape box to a single ``balloon`` super-class."""
    new_boxes = [
        replace(b, cls="balloon") if b.cls in _BALLOON_ANY_MERGE else b for b in ann.boxes
    ]
    return replace(ann, boxes=new_boxes)
