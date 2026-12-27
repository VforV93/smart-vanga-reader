"""Detection loss that skips the classes a page has no labels for.

A corpus that never annotated a class is silent about it, but the stock loss
reads that silence as "none here" and trains the model not to find it. Each
target therefore carries ``unlabelled_classes`` (see
:func:`svr.finetune.train.magiv2_format.boxes_to_hf_target`), and those scores
are left out of the loss for that page only.
"""

from __future__ import annotations

# The focal loss is an independent yes/no per class, so a score this low with
# no matching box costs nothing. Being a constant, it also carries no gradient.
_CONFIDENT_NO: float = -50.0


def masked_detection_loss(
    logits, labels, device, pred_boxes, config, outputs_class=None, outputs_coord=None, **kwargs
):
    """HF's ConditionalDETR loss, minus the unlabelled classes of each page.

    Same signature as the HF loss it replaces. ``logits`` is ``[B, Q, C]`` and
    ``outputs_class`` (the auxiliary decoder layers) is ``[L, B, Q, C]``.
    """
    import torch
    from transformers.loss.loss_deformable_detr import DeformableDetrForObjectDetectionLoss

    mask = torch.stack([t["unlabelled_classes"] for t in labels])[:, None, :]
    logits = logits.masked_fill(mask, _CONFIDENT_NO)
    if outputs_class is not None:
        outputs_class = outputs_class.masked_fill(mask, _CONFIDENT_NO)
    return DeformableDetrForObjectDetectionLoss(
        logits, labels, device, pred_boxes, config, outputs_class, outputs_coord, **kwargs
    )
