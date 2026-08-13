"""magiv3 target-string builder (training only).

The static schema — special tokens, class ordering, category map,
prompts, tokenizer setup — lives with the detector in
:mod:`svr.detect.magiv3_format` because inference needs it too. This
module only owns the training-time transform: given a page's boxes,
produce the ``(text_with_placeholders, boxes_per_placeholder)`` pair
magiv3's processor expects when computing the LM loss.
"""

from __future__ import annotations

from svr.detect.magiv3_format import CLASS_ORDER, CLASS_TAG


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
