"""Torch device + dtype resolution helpers shared by every detector.

Every detector (and the two training loops) used to carry a private
``_resolve_device`` / ``_resolve_dtype`` pair with the same body.
Consolidating them here means the fallback order (cuda → mps → cpu)
is defined in one place and the ``auto`` dtype policy is easy to
compare across model families.

Kept out of :mod:`svr.core` because these functions eagerly import
torch — anything under svr.core must stay torch-free so schema/order/
geometry keep importing in torch-less environments.
"""

from __future__ import annotations


def resolve_device(spec: str):
    """Return a ``torch.device`` for ``spec``.

    ``"auto"`` picks the most capable available: cuda → mps → cpu.
    Any other value is passed straight to ``torch.device(spec)``.
    """
    import torch

    if spec != "auto":
        return torch.device(spec)
    if torch.cuda.is_available():
        return torch.device("cuda")
    if getattr(torch.backends, "mps", None) is not None and torch.backends.mps.is_available():
        return torch.device("mps")
    return torch.device("cpu")


def resolve_dtype(spec: str, device):
    """Return a ``torch.dtype`` for ``spec``.

    ``"auto"`` picks fp16 on cuda (the standard speed/memory win for
    inference-only transformers) and fp32 elsewhere. Callers whose
    loss or training regime is fp16-unstable — DETR's Hungarian matcher
    is the canonical example — should not use this helper and pick
    fp32 explicitly instead. See
    :func:`svr.finetune.train.magiv2_model._resolve_dtype` for that
    variant.
    """
    import torch

    if spec == "auto":
        return torch.float16 if device.type == "cuda" else torch.float32
    return {"fp16": torch.float16, "bf16": torch.bfloat16, "fp32": torch.float32}[spec]
