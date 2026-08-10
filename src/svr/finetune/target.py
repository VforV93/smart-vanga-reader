"""Target class taxonomy for the fine-tune.

We map every source dataset to a small, consistent label set here so
the training loop sees one schema regardless of provenance. This is
intentionally *not* the same as ``svr.labels.schema.CLASSES``:

* ``text`` stays flat (Manga109-s doesn't split speech/thought/narration
  — that split will come from either downstream post-processing or a
  future hand-labeled layer, not from these datasets).
* ``balloon`` is a *container region* class (from MS92's balloon masks)
  distinct from the ``text`` it wraps. The eval schema doesn't carry
  this concept because the deployed detector doesn't emit it yet.
* ``face`` is preserved because Manga109-s labels it separately from
  ``body``; the detector may benefit from the extra supervision even
  if the reader doesn't consume it.

If you're adding a new source, extend ``FINETUNE_CLASSES`` here rather
than reusing the eval schema — keep the two contracts decoupled.
"""

from __future__ import annotations

FINETUNE_CLASSES: tuple[str, ...] = (
    "panel",
    "text",
    "balloon",
    "sfx",
    "character",
    "face",
)

FINETUNE_CLASS_SET = frozenset(FINETUNE_CLASSES)
