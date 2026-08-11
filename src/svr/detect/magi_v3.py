"""Magi v3 detector — base model or with our fine-tuned LoRA adapter.

Two modes, selected by whether ``adapter_dir`` is set:

* **Base** (adapter_dir=None): the stock ``ragavsachdeva/magiv3`` with
  its native prompt ``"Find all panels, texts, characters, and
  speech-bubble tails in the image."`` — emits panel/text/character/tail.
* **Adapter** (adapter_dir=<save-dir>): loads the LoRA adapter written
  by ``svr-finetune train`` and swaps in our extended prompt to emit
  panel/text/balloon/sfx/character/face. Base weights stay frozen, so
  toggling the adapter dir is the only knob you need to compare the
  two modes head-to-head.

The generated string schema is a bare concatenation of
``<class><loc_x1><loc_y1><loc_x2><loc_y2>``. We ignore magiv3's own
``predict_detections_and_associations`` (its class map is hard-coded)
and parse the string ourselves against the extended category map that
lives with the trainer in ``svr.finetune.train.format``.

Coordinates are dequantised per axis via
``pixel = (loc_bin + 0.5) * dim / 1000`` — the ``+0.5`` centres the
bin, matching magiv3's own ``BoxQuantizer.dequantise`` (proc:316-393).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from PIL import Image

from svr.finetune.train.format import (
    CATEGORY_MAP as _TUNED_CATEGORY_MAP,
    TRAIN_PROMPT as _TUNED_PROMPT,
    ensure_special_tokens,
)
from svr.labels.schema import Annotation, Box

_BASE_PROMPT = "Find all panels, texts, characters, and speech-bubble tails in the image."
_BASE_CATEGORY_MAP: dict[str, str] = {
    "<pa": "panel",
    "<te": "text",
    "<ch": "character",
    "<ta": "tail",
}

# Matches four consecutive <loc_N> tokens. The class tag lives immediately
# before this run in the generated string.
_LOC_QUAD_RE = re.compile(r"<loc_(\d+)><loc_(\d+)><loc_(\d+)><loc_(\d+)>")
# Captures the LAST `<xy...>`-style tag ending exactly at the start of a
# loc-quad. We use the first two letters as the class prefix.
_TAG_TAIL_RE = re.compile(r"<([a-z]+)>$")


def _parse_generation(
    text: str, image_size: tuple[int, int], category_map: dict[str, str]
) -> list[Box]:
    w, h = image_size
    out: list[Box] = []
    for m in _LOC_QUAD_RE.finditer(text):
        prefix = text[max(0, m.start() - 40) : m.start()]
        tag_m = _TAG_TAIL_RE.search(prefix)
        if not tag_m:
            continue
        cls = category_map.get(f"<{tag_m.group(1)[:2]}")
        if cls is None:
            continue
        x1_bin, y1_bin, x2_bin, y2_bin = (int(g) for g in m.groups())
        x1 = (x1_bin + 0.5) * w / 1000.0
        y1 = (y1_bin + 0.5) * h / 1000.0
        x2 = (x2_bin + 0.5) * w / 1000.0
        y2 = (y2_bin + 0.5) * h / 1000.0
        if x2 <= x1 + 1 or y2 <= y1 + 1:
            continue
        out.append(Box(cls=cls, xyxy=(x1, y1, x2, y2)))
    return out


def ensure_can_generate(model) -> None:
    """Idempotently make a magiv3 model ready for ``.generate(...)``.

    transformers>=4.50 dropped ``generate`` from ``PreTrainedModel``,
    and magiv3's ``Florence2LanguageForConditionalGeneration`` doesn't
    explicitly declare ``GenerationMixin`` — so ``lm.generate(...)``
    raises AttributeError. Mix it in on the fly against the running
    instance's class, and give it a default GenerationConfig
    (``generation_config`` defaults to None otherwise, which trips
    ``_prepare_generation_config`` at the first generate call).

    Safe to call multiple times; the isinstance check makes it a no-op
    once patched.
    """
    from transformers import GenerationConfig
    from transformers.generation import GenerationMixin

    peft_lm = getattr(model, "language_model", model)
    try:
        from peft import PeftModel
        is_peft = isinstance(peft_lm, PeftModel)
    except ImportError:
        is_peft = False
    inner_lm = peft_lm.base_model.model if is_peft else peft_lm

    lm_cls = inner_lm.__class__
    if not issubclass(lm_cls, GenerationMixin):
        inner_lm.__class__ = type(
            lm_cls.__name__, (lm_cls, GenerationMixin), {}
        )
    if getattr(inner_lm, "generation_config", None) is None:
        inner_lm.generation_config = GenerationConfig.from_model_config(inner_lm.config)


def generate_boxes_for_page(
    model,
    processor,
    device,
    image: Image.Image,
    prompt: str,
    category_map: dict[str, str],
    *,
    num_beams: int = 3,
    max_new_tokens: int = 1024,
) -> list[Box]:
    """Run one page through magiv3's fused encoder + language decoder.

    Assumes ``model`` is already loaded, on ``device``, in ``.eval()``
    mode, and has been through :func:`ensure_can_generate`. Same
    forward path as :meth:`MagiV3Predictor.predict_pages`, factored
    out so the trainer can call it without instantiating a Predictor.
    """
    import torch

    peft_lm = getattr(model, "language_model", model)
    try:
        from peft import PeftModel
        is_peft = isinstance(peft_lm, PeftModel)
    except ImportError:
        is_peft = False
    inner_lm = peft_lm.base_model.model if is_peft else peft_lm

    w, h = image.size
    batch = processor(
        batch_input_text=[prompt],
        batch_input_list_of_list_of_bboxes=[[]],
        batch_images=[image],
        padding=True, truncation=True,
        max_input_length_including_image_tokens=1024,
        max_output_length=1024,
        return_tensors="pt", dtype=model.dtype, device=device,
    )
    with torch.no_grad():
        image_features = model._encode_image(batch["pixel_values"])
        txt_embeds = inner_lm.get_input_embeddings()(batch["input_ids"])
        inputs_embeds, fused_attn = model._merge_input_ids_with_image_features(
            image_features, txt_embeds
        )
        gen = peft_lm.generate(
            inputs_embeds=inputs_embeds,
            attention_mask=fused_attn.to(inputs_embeds.dtype),
            max_new_tokens=max_new_tokens,
            num_beams=num_beams,
            do_sample=False,
            use_cache=False,
        )
    text = processor.tokenizer.batch_decode(gen, skip_special_tokens=False)[0]
    return _parse_generation(text, (w, h), category_map)


def _resolve_device(device: str):
    import torch

    if device != "auto":
        return torch.device(device)
    if torch.cuda.is_available():
        return torch.device("cuda")
    if getattr(torch.backends, "mps", None) is not None and torch.backends.mps.is_available():
        return torch.device("mps")
    return torch.device("cpu")


def _resolve_dtype(dtype: str, device):
    import torch

    if dtype == "auto":
        return torch.float16 if device.type == "cuda" else torch.float32
    return {"fp16": torch.float16, "bf16": torch.bfloat16, "fp32": torch.float32}[dtype]


@dataclass
class MagiV3Predictor:
    model_id: str = "ragavsachdeva/magiv3"
    adapter_dir: Path | None = None
    device: str = "auto"
    dtype: str = "auto"
    num_beams: int = 3
    max_new_tokens: int = 1024
    # Post-process: drop text boxes contained by this fraction inside a
    # balloon. 0.0 disables (default). See the docstring on
    # ``suppress_text_inside_balloon`` — with dual-labeled GT (text +
    # balloon both annotated), enabling this destroys legitimate text
    # detections. Only turn on for legacy single-label GT.
    text_in_balloon_suppression: float = 0.0
    # Per-class NMS IoU threshold for text/balloon/sfx/character/face
    # (None = disabled). Purely per-class — never compares boxes of
    # different classes, so text vs balloon / face vs character are
    # left alone (both meaningful in the dual-label taxonomy).
    nms_iou: float | None = None
    # Panel dedupe threshold — separate from ``nms_iou`` because panels
    # need a much higher threshold. Adjacent panels sit edge-to-edge
    # and rarely exceed ~0.2 IoU with a neighbor; a true duplicate
    # panel prediction overlaps at ~1.0. 0.85 kills genuine dupes
    # without merging any legitimate panel pair. Set to 1.0 to disable.
    panel_nms_iou: float = 0.85
    _model: object = field(default=None, init=False, repr=False)
    _processor: object = field(default=None, init=False, repr=False)
    _device: object = field(default=None, init=False, repr=False)
    _prompt: str = field(default="", init=False, repr=False)
    _cat_map: dict[str, str] = field(default_factory=dict, init=False, repr=False)

    def _ensure_loaded(self) -> None:
        if self._model is not None:
            return
        from transformers import AutoModel, AutoProcessor

        device = _resolve_device(self.device)
        dtype = _resolve_dtype(self.dtype, device)

        processor = AutoProcessor.from_pretrained(self.model_id, trust_remote_code=True)
        model = AutoModel.from_pretrained(
            self.model_id,
            trust_remote_code=True,
            torch_dtype=dtype,
            attn_implementation="eager",
        )
        if hasattr(model.language_model, "gradient_checkpointing_disable"):
            model.language_model.gradient_checkpointing_disable()

        if self.adapter_dir is not None:
            # New special tokens must be registered + embedding resized
            # BEFORE loading the adapter so peft's tensor shapes align.
            ensure_special_tokens(processor.tokenizer)
            model.language_model.resize_token_embeddings(len(processor.tokenizer))
            from peft import PeftModel

            model.language_model = PeftModel.from_pretrained(
                model.language_model, str(self.adapter_dir)
            )
            # Load the shared embedding if the trainer saved one — from
            # v2 onward we unfreeze it directly rather than through
            # peft's ``modules_to_save`` (which mis-handles BART weight
            # tying), so it lives as a separate ``shared_embedding.pt``.
            shared_pt = Path(self.adapter_dir) / "shared_embedding.pt"
            if shared_pt.exists():
                import torch

                state = torch.load(shared_pt, map_location="cpu")
                inner = model.language_model.base_model.model
                inner.model.shared.load_state_dict(state)
            self._prompt = _TUNED_PROMPT
            self._cat_map = _TUNED_CATEGORY_MAP
        else:
            self._prompt = _BASE_PROMPT
            self._cat_map = _BASE_CATEGORY_MAP

        model = model.to(device).eval()
        ensure_can_generate(model)

        self._model = model
        self._processor = processor
        self._device = device

    def predict_pages(self, pages: Iterable[Path]) -> list[Annotation]:
        """Run the (possibly adapter-loaded) model on each page.

        Uses the shared :func:`generate_boxes_for_page` for the actual
        forward pass so the trainer's mid-training eval sees the exact
        same pipeline as production inference.
        """
        self._ensure_loaded()
        anns: list[Annotation] = []
        for path in pages:
            image = Image.open(path).convert("RGB")
            w, h = image.size
            boxes = generate_boxes_for_page(
                self._model,
                self._processor,
                self._device,
                image,
                self._prompt,
                self._cat_map,
                num_beams=self.num_beams,
                max_new_tokens=self.max_new_tokens,
            )
            boxes = self._postprocess(boxes)
            anns.append(Annotation(image=path.name, width=w, height=h, boxes=boxes))
        return anns

    def _postprocess(self, boxes: list[Box]) -> list[Box]:
        """Apply the configured post-processing chain.

        Semantic model magi_v3 was trained under: ``text`` and
        ``balloon`` are DISTINCT annotations for the same physical
        speech bubble (tight text bbox + balloon shape), NOT
        duplicates. Same for ``face`` inside ``character`` (both are
        meaningful). Cross-class suppression between any of those
        pairs would destroy legitimate detections, so we don't do it
        by default.

        Order of ops:
          1. text-in-balloon suppression — off by default. Enable
             ONLY for legacy single-label GT that doesn't dual-label
             text and balloon. See suppress_text_inside_balloon.
          2. per-class NMS on text/balloon/sfx/character/face —
             opt-in via ``nms_iou``. Dedupes near-copies WITHIN each
             class. Never compares across classes.
          3. panel NMS at ``panel_nms_iou`` (default 0.85) — kills
             true duplicate panels while safely preserving the low-
             IoU overlaps that adjacent panels naturally have.
        """
        from svr.detect.postprocess import nms_per_class, suppress_text_inside_balloon

        if self.adapter_dir is not None and self.text_in_balloon_suppression > 0.0:
            boxes = suppress_text_inside_balloon(
                boxes, containment_threshold=self.text_in_balloon_suppression
            )
        panels = [b for b in boxes if b.cls == "panel"]
        others = [b for b in boxes if b.cls != "panel"]
        if self.nms_iou is not None:
            others = nms_per_class(others, self.nms_iou)
        if self.panel_nms_iou < 1.0:
            panels = nms_per_class(panels, self.panel_nms_iou)
        return panels + others


def annotation_to_json(ann: Annotation) -> dict:
    return {
        "image": ann.image,
        "width": ann.width,
        "height": ann.height,
        "flags": sorted(ann.flags),
        "boxes": [
            {"cls": b.cls, "xyxy": list(b.xyxy), "score": b.score} for b in ann.boxes
        ],
    }


def write_predictions(anns: Iterable[Annotation], out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for ann in anns:
        dest = out_dir / f"{Path(ann.image).stem}.json"
        dest.write_text(json.dumps(annotation_to_json(ann), indent=2))
        written.append(dest)
    return written
