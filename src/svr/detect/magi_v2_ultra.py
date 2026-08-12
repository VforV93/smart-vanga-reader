"""magi_v2_ultra detector — inference adapter for the fine-tuned model.

Loads the ``ConditionalDetrForObjectDetection`` checkpoint written by
``svr-finetune train-magiv2`` (a standard HF save directory) and
emits predictions on our native schema.

Native output classes (7): ``panel``, ``text``, ``character``, ``tail``,
``face``, ``balloon``, ``sfx``. Mapped to SVR canonical classes at the
adapter boundary:

    model output   -> SVR canonical class
    panel          -> panel
    text           -> text                   (canonical since v3 schema)
    character      -> character
    tail           -> tail                   (finetune pseudo)
    face           -> face                   (finetune pseudo)
    balloon        -> speech_balloon         (v1 default; a follow-up
                                              essential/thought/narration
                                              classifier will refine this)
    sfx            -> sfx

Unlike :class:`svr.detect.magi_v2.MagiV2Predictor`, this adapter does
NOT run TrOCR or the crop-embedding ViT — the fine-tuned model only
owns the detection head. Skipping those two ~450 MB sub-models is what
makes this materially faster on CPU than stock Magi v2.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from PIL import Image

from svr.core.schema import Annotation, Box


# Model output class name -> SVR canonical class name. See module
# docstring for the rationale. Keep in sync with
# svr.finetune.train.magiv2_format.CLASS_ORDER.
_CLASS_REMAP: dict[str, str] = {
    "panel": "panel",
    "text": "text",
    "character": "character",
    "tail": "tail",
    "face": "face",
    "balloon": "speech_balloon",
    "sfx": "sfx",
}


def _hf_output_to_boxes(
    post: dict, id2label: dict[int, str]
) -> list[Box]:
    """Convert one page's ``post_process_object_detection`` output to Boxes.

    HF's post-process returns ``{"scores": [K], "labels": [K], "boxes": [K,4]}``
    where boxes are in absolute xyxy in the ORIGINAL image size and
    labels are raw class ids. We remap the class id through the
    checkpoint's ``id2label`` (which was baked in at fine-tune time via
    :data:`svr.finetune.train.magiv2_format.ID2LABEL`) and then through
    :data:`_CLASS_REMAP` to reach canonical SVR class names.

    Boxes whose model class isn't in :data:`_CLASS_REMAP` are dropped —
    prevents an unrecognised class from leaking into downstream code
    that only knows the canonical schema.
    """
    scores = post["scores"].tolist()
    labels = post["labels"].tolist()
    boxes = post["boxes"].tolist()
    out: list[Box] = []
    for score, label_id, xyxy in zip(scores, labels, boxes, strict=True):
        raw_cls = id2label.get(int(label_id))
        if raw_cls is None:
            continue
        cls = _CLASS_REMAP.get(raw_cls)
        if cls is None:
            continue
        x1, y1, x2, y2 = xyxy
        if x2 - x1 < 1 or y2 - y1 < 1:
            continue
        out.append(
            Box(cls=cls, xyxy=(float(x1), float(y1), float(x2), float(y2)), score=float(score))
        )
    return out


def _resolve_device(device: str):
    import torch

    if device != "auto":
        return torch.device(device)
    if torch.cuda.is_available():
        return torch.device("cuda")
    if getattr(torch.backends, "mps", None) is not None and torch.backends.mps.is_available():
        return torch.device("mps")
    return torch.device("cpu")


@dataclass
class MagiV2UltraPredictor:
    """Predictor for a fine-tuned magi_v2_ultra checkpoint.

    ``weights_dir`` is the HF save directory written by
    ``svr-finetune train-magiv2`` (contains ``config.json``,
    ``model.safetensors``, and the image processor config).
    ``score_threshold`` is applied inside HF's
    ``post_process_object_detection`` — anything below is dropped
    before boxes reach downstream code.
    """

    weights_dir: Path
    device: str = "auto"
    score_threshold: float = 0.3
    _model: object = field(default=None, init=False, repr=False)
    _processor: object = field(default=None, init=False, repr=False)
    _device: object = field(default=None, init=False, repr=False)

    def _ensure_loaded(self) -> None:
        if self._model is not None:
            return
        from transformers import (
            ConditionalDetrForObjectDetection,
            ConditionalDetrImageProcessor,
        )

        device = _resolve_device(self.device)
        # fp32 on CPU (only supported), fp16 on GPU if the checkpoint
        # was saved in fp16 — HF's from_pretrained honours the config's
        # ``torch_dtype`` when it's set, so we don't override here.
        model = ConditionalDetrForObjectDetection.from_pretrained(str(self.weights_dir))
        processor = ConditionalDetrImageProcessor.from_pretrained(str(self.weights_dir))
        model = model.to(device).eval()
        self._model = model
        self._processor = processor
        self._device = device

    def predict_pages(self, pages: Iterable[Path]) -> list[Annotation]:
        """Run the fine-tuned detector on each page. Single-image batches.

        Kept single-page for now: DETR memory scales quadratically with
        the padded batch dimension (via 2D positional encodings), and
        our pages vary widely in size — batching without sorting by
        aspect ratio would balloon memory. Single-page keeps the CPU
        working set predictable.
        """
        import torch

        self._ensure_loaded()
        anns: list[Annotation] = []
        for path in pages:
            image = Image.open(path).convert("RGB")
            w, h = image.size
            with torch.no_grad():
                proc = self._processor(images=[image], return_tensors="pt")
                proc = {k: v.to(self._device) for k, v in proc.items()}
                out = self._model(**proc)
                target_sizes = torch.tensor([[h, w]], device=self._device)
                post = self._processor.post_process_object_detection(
                    out,
                    threshold=self.score_threshold,
                    target_sizes=target_sizes,
                )[0]
            boxes = _hf_output_to_boxes(post, self._model.config.id2label)
            anns.append(Annotation(image=path.name, width=w, height=h, boxes=boxes))
        return anns
