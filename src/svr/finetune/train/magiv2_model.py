"""Build the magi_v2_ultra fine-tune model by extracting Magi v2's DETR.

Magi v2's outer wrapper (``Magiv2Model``) bundles three sub-models:

* ``detection_transformer`` — an HF ``ConditionalDetrModel`` (ResNet-50
  backbone + 6-layer encoder-decoder). This is the piece we care about.
* ``crop_embedding_model`` — a ViT-MAE for character re-id (used only at
  chapter-level association time).
* ``ocr_model`` — TrOCR for reading balloon text.

For fine-tuning we want a **standalone** HF
``ConditionalDetrForObjectDetection`` — that class has HF's built-in
Hungarian matcher + focal-CE + L1 + GIoU loss wired into ``.forward``
(we wrap it to skip classes a page has no labels for, see ``magiv2_loss``),
so plugging into ``Trainer``-style loops is trivial. Magi's outer
wrapper implements its own matcher but only for association loss;
plain detection loss lives in the HF sibling.

Approach:

1. Instantiate a fresh ``ConditionalDetrForObjectDetection`` with our
   7-class ``id2label`` and ``num_queries=305`` (Magi's own value —
   matches p99+headroom on our corpus; see ``scripts/analyze_box_counts.py``).
2. Load Magi v2, copy ``detection_transformer.state_dict()`` into the
   new model's ``.model`` attribute (same ``ConditionalDetrModel``
   class, so the keys line up 1:1).
3. Copy the first 4 rows of Magi's ``class_labels_classifier`` into
   ours (``[panel, text, character, tail]`` — see
   :data:`MAGI_V2_ROW_TRANSFER`). Rows 4-6 (face/balloon/sfx) start
   from the HF default init.
4. Copy Magi's ``bbox_predictor`` state_dict wholesale — that MLP is
   class-agnostic (same 4-dim output regardless of ``num_labels``).
5. Free Magi v2 (drop the reference) so the ~1.6 GB wrapper leaves RAM
   before training.

The result is a small (~50M param) HF-native object detector with 4
pretrained class heads and 3 fresh ones, ready to fine-tune.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from svr.detect.device import resolve_device
from svr.finetune.train.magiv2_format import (
    CLASS_ORDER,
    ID2LABEL,
    LABEL2ID,
    MAGI_V2_ROW_TRANSFER,
)
from svr.finetune.train.magiv2_loss import masked_detection_loss

# Number of object queries. Set at Magi's native value (305) so the
# pretrained query embeddings transfer verbatim; our p99 box count is
# 139 (see scripts/analyze_box_counts.py), giving comfortable headroom.
NUM_QUERIES: int = 305


@dataclass
class MagiV2UltraModelConfig:
    magi_v2_id: str = "ragavsachdeva/magiv2"
    device: str = "auto"   # "auto" -> cuda > mps > cpu
    dtype: str = "auto"    # "auto" -> fp32 (DETR loss is picky about fp16)
    num_queries: int = NUM_QUERIES


def _resolve_dtype(dtype: str):
    """DETR-flavoured dtype resolution.

    Deliberately not :func:`svr.detect.device.resolve_dtype` — that
    helper's ``auto`` policy is "fp16 on cuda", which is the right call
    for generative transformers but breaks the Hungarian matcher on
    log-softmax that ConditionalDETR trains under. Every DETR variant
    trains in fp32 (or bf16 on Ampere+); we stick to fp32 by default.
    """
    import torch

    if dtype == "auto":
        return torch.float32
    return {"fp16": torch.float16, "bf16": torch.bfloat16, "fp32": torch.float32}[dtype]


def _build_hf_detr(magi_detection_cfg, num_queries: int):
    """Fresh ``ConditionalDetrForObjectDetection`` from Magi's DETR config."""
    from copy import deepcopy

    from transformers import ConditionalDetrConfig, ConditionalDetrForObjectDetection

    # Magi ships its DETR config as a plain dict on the wrapper — dump
    # to dict, override the pieces that changed, feed back through
    # ``ConditionalDetrConfig.from_dict``. This keeps every default
    # (d_model, layer counts, loss coefficients, etc.) identical to
    # what the checkpoint was trained under.
    cfg_dict = deepcopy(
        magi_detection_cfg.to_dict()
        if hasattr(magi_detection_cfg, "to_dict")
        else magi_detection_cfg
    )
    cfg_dict.update(
        num_labels=len(CLASS_ORDER),
        id2label=ID2LABEL,
        label2id=LABEL2ID,
        num_queries=num_queries,
        # Do NOT re-download the timm ResNet-50 weights during init:
        # we'll overwrite them from Magi's checkpoint in the next step.
        use_pretrained_backbone=False,
    )
    cfg = ConditionalDetrConfig.from_dict(cfg_dict)
    return ConditionalDetrForObjectDetection(cfg)


def _load_magi_v2_stripped(magi_v2_id: str):
    """Load Magi v2 with OCR disabled.

    We only need the DETR sub-model. OCR is a separate encoder-decoder
    that can be dropped by config — its checkpoint tensors just land
    as unused keys (a warning, not an error). ``disable_crop_embeddings``
    is NOT safe to set: it reshapes ``text_character_matching_head``
    (dim ``3*d_model + 2*crop_hidden`` -> ``3*d_model``), which then
    fails to load the pretrained weights with a size mismatch. So we
    keep crop embeddings on the model even though we don't call the
    association path.
    """
    from transformers import AutoConfig, AutoModel

    cfg = AutoConfig.from_pretrained(magi_v2_id, trust_remote_code=True)
    cfg.disable_ocr = True
    # As in svr.detect.magi_v2: Magi's checkpoint already ships the
    # ResNet-50 detection backbone, so preloading ImageNet weights is
    # wasteful and noisy.
    cfg.detection_model_config.use_pretrained_backbone = False

    magi = AutoModel.from_pretrained(magi_v2_id, trust_remote_code=True, config=cfg)
    magi.eval()
    return magi


def _transfer_weights(magi, hf_detr) -> None:
    """Copy Magi v2's DETR weights into our fresh HF detector."""
    import torch

    # 1. Backbone + encoder + decoder + query embeddings — same class
    #    (``ConditionalDetrModel``) on both sides. ``strict=False``
    #    tolerates the odd key drift between transformers minor versions;
    #    we log the mismatched keys for debug.
    incompat = hf_detr.model.load_state_dict(
        magi.detection_transformer.state_dict(), strict=False
    )
    if incompat.missing_keys:
        print(f"[magi_v2_ultra] backbone/decoder missing keys: {incompat.missing_keys[:5]}"
              f"{'…' if len(incompat.missing_keys) > 5 else ''} "
              f"({len(incompat.missing_keys)} total)")
    if incompat.unexpected_keys:
        print(f"[magi_v2_ultra] backbone/decoder unexpected keys: {incompat.unexpected_keys[:5]}"
              f"{'…' if len(incompat.unexpected_keys) > 5 else ''} "
              f"({len(incompat.unexpected_keys)} total)")

    # 2. Class classifier — copy Magi's 4 rows into our first 4. Rest
    #    stays at HF init. Bias too. Wrap in no_grad so the copy
    #    doesn't accidentally record a graph edge.
    with torch.no_grad():
        m_w = magi.class_labels_classifier.weight  # [4, d_model]
        m_b = magi.class_labels_classifier.bias    # [4]
        h_w = hf_detr.class_labels_classifier.weight  # [7, d_model]
        h_b = hf_detr.class_labels_classifier.bias    # [7]
        for magi_row, our_row in MAGI_V2_ROW_TRANSFER:
            h_w[our_row].copy_(m_w[magi_row])
            h_b[our_row].copy_(m_b[magi_row])

        # 3. bbox_predictor: class-agnostic MLP -> direct state_dict transfer.
        hf_detr.bbox_predictor.load_state_dict(
            magi.bbox_predictor.state_dict(), strict=True
        )


def load_magiv2_ultra(cfg: MagiV2UltraModelConfig) -> tuple[Any, Any, Any, Any]:
    """Build the fine-tune model + its image processor.

    Returns ``(model, image_processor, device, dtype)``. The model has
    Magi v2's DETR weights installed for the shared body and for the
    ``[panel, text, character, tail]`` class rows; the new class rows
    (``face``, ``balloon``, ``sfx``) start from HF init.
    """
    from transformers import ConditionalDetrImageProcessor

    device = resolve_device(cfg.device)
    dtype = _resolve_dtype(cfg.dtype)

    magi = _load_magi_v2_stripped(cfg.magi_v2_id)
    hf_detr = _build_hf_detr(magi.config.detection_model_config, cfg.num_queries)
    _transfer_weights(magi, hf_detr)
    hf_detr.loss_function = masked_detection_loss
    del magi  # free the ~500 MB wrapper before moving hf_detr to device

    hf_detr = hf_detr.to(device=device, dtype=dtype)

    # Reuse Magi's preprocessing config verbatim — mean/std/rescale +
    # 800/1333 sizing, exactly what the checkpoint saw during training.
    # ``ConditionalDetrImageProcessor.from_pretrained`` pulls the
    # ``crop_embedding_image_preprocessing_config`` by default; we want
    # ``detection_image_preprocessing_config``, so instantiate directly.
    proc_cfg = dict(
        do_resize=True,
        do_rescale=True,
        do_normalize=True,
        do_pad=True,
        format="coco_detection",
        image_mean=[0.485, 0.456, 0.406],
        image_std=[0.229, 0.224, 0.225],
        rescale_factor=1 / 255.0,
        size={"longest_edge": 1333, "shortest_edge": 800},
    )
    image_processor = ConditionalDetrImageProcessor(**proc_cfg)

    return hf_detr, image_processor, device, dtype
