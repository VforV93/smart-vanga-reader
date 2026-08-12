"""magiv3 target-string schema, shared by inference and training.

Format (verbatim mirror of magiv3's native serialisation)::

    <panel><loc_x1><loc_y1><loc_x2><loc_y2><panel>...<text><loc_...>...

* Tags are BART special tokens; the fine-tuned ones are registered by
  :func:`ensure_special_tokens`.
* Box coordinates are quantised per-image by the processor's
  ``BoxQuantizer`` — training hands it raw pixel ``(x1, y1, x2, y2)`` and
  inference reverses the quantisation with a per-axis dequant.
* The three-character prefix of each tag (``<pa``, ``<te``, ``<ba``,
  ``<sf``, ``<ch``, ``<fa``) is what magiv3's decoder uses to map back
  to a class label — see :data:`TUNED_CATEGORY_MAP`. New tags were
  chosen so all seven prefixes stay unique.

Two operating modes share this module:

* **Base** (stock magiv3, no LoRA adapter) uses :data:`BASE_PROMPT` and
  :data:`BASE_CATEGORY_MAP`; emits panel / text / character / tail.
* **Tuned** (our LoRA adapter) uses :data:`TUNED_PROMPT` and
  :data:`TUNED_CATEGORY_MAP`; emits panel / text / balloon / sfx /
  character / face. ``<tail>`` is intentionally dropped from training
  targets so toggling the adapter off recovers the base tail head.
"""

from __future__ import annotations

# ── Tuned taxonomy (LoRA fine-tune) ─────────────────────────────────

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
TUNED_CATEGORY_MAP: dict[str, str] = {
    "<pa": "panel",
    "<te": "text",
    "<ba": "balloon",
    "<sf": "sfx",
    "<ch": "character",
    "<fa": "face",
    # Kept for parsing base-model outputs when the adapter is disabled.
    "<ta": "tail",
}

# Prompt sent to the encoder when the LoRA adapter is loaded. Enumerates
# only the classes we supervise — tail is intentionally omitted.
TUNED_PROMPT: str = (
    "Find all panels, texts, balloons, sfx, characters, and faces in the image."
)


# ── Base taxonomy (stock magiv3, no adapter) ────────────────────────

BASE_PROMPT: str = (
    "Find all panels, texts, characters, and speech-bubble tails in the image."
)
BASE_CATEGORY_MAP: dict[str, str] = {
    "<pa": "panel",
    "<te": "text",
    "<ch": "character",
    "<ta": "tail",
}


# ── Tokenizer setup ─────────────────────────────────────────────────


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
