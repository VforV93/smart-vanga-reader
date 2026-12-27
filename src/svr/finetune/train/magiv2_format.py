"""magi_v2_ultra: static class-mapping schema shared by train and inference.

Kept in one place because the training target builder, the model
classifier's ``id2label``/``label2id``, the inference adapter, and the
weight-transfer step (copying Magi v2's 4-class rows into our 7-class
head) all need to agree on the same integer ids.

Class ordering rationale:

* The first four ids match Magi v2's native output order so we can copy
  its ``class_labels_classifier.weight`` rows straight in at init time
  and start from a working detector for panel/text/character/tail
  rather than random noise. Magi v2's processor never exposes the id
  order explicitly, but the pretrained head, the ``_get_indices_of_*``
  helpers, and the ``LABEL_0..LABEL_3`` in the config all imply
  ``[panel, text, character, tail]`` (verified by loading the model and
  checking which classifier rows produce which detections).
* The last three (``face``, ``balloon``, ``sfx``) are the new classes
  fine-tuned from Manga109-s + MS92.
* ``tail`` is annotated by neither Manga109-s nor MS92. Their pages should
  list it as unlabelled so the loss skips it (``magiv2_loss``); it is then
  learned from the corpora that do label it and from the pages a tail
  overlay covers. The older overlay came from stock Magi v2, whose boxes
  are loose; Claude's comes from ``svr-labeler corpus --tails-only``.
"""

from __future__ import annotations

# Ordered ids. Do not reorder — the model extraction module keys the
# weight copy on these positions.
CLASS_ORDER: tuple[str, ...] = (
    "panel",      # 0 — matches Magi v2 LABEL_0
    # Flat text; the balloon-in-text mapping happens downstream.
    "text",       # 1 — matches Magi v2 LABEL_1
    "character",  # 2 — matches Magi v2 LABEL_2
    "tail",       # 3 — matches Magi v2 LABEL_3
    "face",       # 4 — new
    "balloon",    # 5 — new
    "sfx",        # 6 — new
)

# id -> class name and class name -> id. Consumed by HF's DETR head via
# id2label / label2id, and by the target-builder below.
ID2LABEL: dict[int, str] = {i: c for i, c in enumerate(CLASS_ORDER)}
LABEL2ID: dict[str, int] = {c: i for i, c in ID2LABEL.items()}

# Which rows in Magi v2's 4-class classifier map into which rows in our
# 7-class one. Reused by the extraction module to seed the classifier
# and bbox head with pretrained weights (rest random-init'd).
MAGI_V2_ROW_TRANSFER: tuple[tuple[int, int], ...] = (
    (0, 0),  # panel     magi_v2:0 -> ours:0
    (1, 1),  # text      magi_v2:1 -> ours:1
    (2, 2),  # character magi_v2:2 -> ours:2
    (3, 3),  # tail      magi_v2:3 -> ours:3
)

# Classes that are trained from real annotations. ``tail`` is not in this
# set — Manga109-s and MS92 don't annotate it.
CORPUS_SUPERVISED: frozenset[str] = frozenset(
    {"panel", "text", "character", "face", "balloon", "sfx"}
)


def boxes_to_hf_target(
    boxes: list[dict],
    width: int,
    height: int,
    unlabelled_classes: tuple[str, ...],
) -> dict:
    """Convert our on-disk box dicts into an HF ConditionalDETR target dict.

    HF's ``ConditionalDetrForObjectDetection`` forward accepts ``labels``
    as a per-image dict with the first two keys:

    * ``class_labels`` — LongTensor of shape ``[N]`` with class ids
    * ``boxes`` — FloatTensor of shape ``[N, 4]`` in NORMALISED
      ``[center_x, center_y, width, height]`` format, values in ``[0,1]``
    * ``unlabelled_classes`` — BoolTensor of shape ``[len(CLASS_ORDER)]``,
      true for classes this page has no annotations for. Read by
      :func:`svr.finetune.train.magiv2_loss.masked_detection_loss`.

    Boxes whose class isn't in :data:`LABEL2ID` are silently dropped —
    the dataset stage should already have filtered them, but we do it
    here too so a stray label can't crash training.
    """
    import torch

    class_ids: list[int] = []
    cxcywh: list[list[float]] = []
    for b in boxes:
        cls = b.get("cls")
        if cls not in LABEL2ID:
            continue
        x1, y1, x2, y2 = b["xyxy"]
        w = max(0.0, float(x2) - float(x1))
        h = max(0.0, float(y2) - float(y1))
        if w <= 0 or h <= 0:
            continue
        cx = (float(x1) + float(x2)) * 0.5 / width
        cy = (float(y1) + float(y2)) * 0.5 / height
        cxcywh.append([cx, cy, w / width, h / height])
        class_ids.append(LABEL2ID[cls])

    return {
        "class_labels": torch.tensor(class_ids, dtype=torch.long),
        "boxes": torch.tensor(cxcywh, dtype=torch.float32).reshape(-1, 4),
        "unlabelled_classes": torch.tensor([c in unlabelled_classes for c in CLASS_ORDER]),
    }
