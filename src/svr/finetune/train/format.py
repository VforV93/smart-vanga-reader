"""magiv3 target-string encoding for our six-class taxonomy.

Format (verbatim mirror of magiv3's native serialisation)::

    <panel><loc_x1><loc_y1><loc_x2><loc_y2><panel>...<text><loc_...>...

* Tags are BART special tokens; they're registered once by
  :func:`ensure_special_tokens`.
* Box coordinates are quantised per-image by the processor's
  ``BoxQuantizer`` — we hand it raw pixel ``(x1, y1, x2, y2)`` and let
  the processor emit the ``<loc_N>`` tokens.
* The three-character prefix of each tag (``<pa``, ``<te``, ``<ba``,
  ``<sf``, ``<ch``, ``<fa``) is what magiv3's decoder uses to map back
  to a class label — see the extended ``CATEGORY_MAP`` below. We
  chose the new tags precisely so all seven prefixes stay unique.

We intentionally drop magiv3's native ``<tail>`` from *training*
targets: the base weights stay frozen (LoRA) and the adapter is
toggled off when you want tail predictions back.
"""

from __future__ import annotations

# Order matters — determines the sequence in which boxes are serialised
# inside a page's target string. Grouping by class keeps the LM's
# generation stable (and matches the pattern magiv3 was trained on).
CLASS_ORDER: tuple[str, ...] = (
    "panel",
    "text",
    "balloon",
    "sfx",
    "character",
    "face",
)

# Class -> special token used in the target string.
CLASS_TAG: dict[str, str] = {
    "panel": "<panel>",
    "text": "<text>",
    "balloon": "<balloon>",
    "sfx": "<sfx>",
    "character": "<character>",
    "face": "<face>",
}

# Tokens we need to ADD to magiv3's tokenizer (the rest are already there).
NEW_SPECIAL_TOKENS: tuple[str, ...] = ("<balloon>", "<sfx>", "<face>")

# 3-char prefix -> class name. Used at decode time to parse the model's
# generated string back into (class, xyxy) tuples. Extends magiv3's
# hard-coded {<pa,<te,<ch,<ta} map with our three new classes.
CATEGORY_MAP: dict[str, str] = {
    "<pa": "panel",
    "<te": "text",
    "<ba": "balloon",
    "<sf": "sfx",
    "<ch": "character",
    "<fa": "face",
    # Kept for parsing base-model outputs when the adapter is disabled.
    "<ta": "tail",
}

# Training prompt sent to the encoder. Enumerates only the classes we
# supervise — tail is intentionally omitted (see module docstring).
TRAIN_PROMPT: str = (
    "Find all panels, texts, balloons, sfx, characters, and faces in the image."
)


def build_target(
    boxes: list[dict], class_order: tuple[str, ...] = CLASS_ORDER
) -> tuple[str, list[list[tuple[float, float, float, float]]]]:
    """Assemble the ``(text_with_placeholders, boxes_per_placeholder)`` pair.

    Consumes our on-disk box dicts (``{"cls": ..., "xyxy": [...]}``)
    and produces the two structures magiv3's processor expects:

    * A text string with one ``{}`` per box, prefixed by the class tag.
    * A list-of-lists of bounding boxes, one *inner list per placeholder*
      (each inner list holds exactly one box — the processor supports
      multi-box placeholders but we serialise one box per tag for clarity).

    Boxes whose class isn't in ``CLASS_TAG`` are silently skipped rather
    than crashing training on a stray label (e.g. a ``text`` box in a
    dataset we later strip out).
    """
    known = [b for b in boxes if b["cls"] in CLASS_TAG]
    known.sort(key=lambda b: class_order.index(b["cls"]))

    text_parts: list[str] = []
    per_placeholder: list[list[tuple[float, float, float, float]]] = []
    for b in known:
        text_parts.append(f"{CLASS_TAG[b['cls']]}{{}}")
        x1, y1, x2, y2 = b["xyxy"]
        per_placeholder.append([(float(x1), float(y1), float(x2), float(y2))])
    return "".join(text_parts), per_placeholder


def ensure_special_tokens(tokenizer) -> int:
    """Register the new class tags on the tokenizer.

    Returns the number of tokens added — the caller uses this to decide
    whether ``model.resize_token_embeddings(...)`` is necessary. Safe to
    call repeatedly: tokens already registered are treated as no-ops.
    """
    existing = set(getattr(tokenizer, "additional_special_tokens", []) or [])
    to_add = [t for t in NEW_SPECIAL_TOKENS if t not in existing]
    if not to_add:
        return 0
    return tokenizer.add_special_tokens(
        {"additional_special_tokens": list(existing) + to_add}
    )
