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
    # balloon. 0.0 disables. Only meaningful in adapter mode (base magiv3
    # doesn't emit "balloon"). Defaults on because leaving both causes
    # a text/balloon double-prediction on every speech bubble.
    text_in_balloon_suppression: float = 0.8
    # Per-class NMS IoU threshold (None = disabled). Applies to all
    # emitted classes except panel (panels are well-separated by
    # construction; NMS on them would drop legitimate adjacent panels).
    nms_iou: float | None = None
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

        # transformers>=4.50 dropped ``generate`` from ``PreTrainedModel``,
        # and magiv3's ``Florence2LanguageForConditionalGeneration`` doesn't
        # explicitly declare ``GenerationMixin`` — so ``lm.generate(...)``
        # raises AttributeError. Mix it in on the fly against the running
        # instance's class, and give it a default GenerationConfig
        # (``generation_config`` defaults to None otherwise, which trips
        # ``_prepare_generation_config`` at the first generate call).
        from transformers import GenerationConfig
        from transformers.generation import GenerationMixin

        peft_lm = getattr(model, "language_model", model)
        # ``peft_lm`` is either a ``PeftModel`` (adapter mode) or the
        # raw ``Florence2LanguageForConditionalGeneration`` (base mode).
        # Both have a ``base_model`` attribute — but only peft's has an
        # inner ``.model`` that unwraps to the real HF module.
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

        self._model = model
        self._processor = processor
        self._device = device

    def predict_pages(self, pages: Iterable[Path]) -> list[Annotation]:
        """Run the (possibly adapter-loaded) model on each page.

        We reproduce magiv3's fused-encoder input path (image features
        merged with prompt token embeddings) and call
        ``language_model.generate`` directly, because the top-level
        ``forward`` returns association matrices instead of the
        Seq2Seq output ``.generate`` expects.
        """
        import torch

        self._ensure_loaded()
        model = self._model
        processor = self._processor
        anns: list[Annotation] = []

        peft_lm = getattr(model, "language_model", model)
        # ``peft_lm`` is either a ``PeftModel`` (adapter mode) or the
        # raw ``Florence2LanguageForConditionalGeneration`` (base mode).
        # Both have a ``base_model`` attribute — but only peft's has an
        # inner ``.model`` that unwraps to the real HF module.
        try:
            from peft import PeftModel
            is_peft = isinstance(peft_lm, PeftModel)
        except ImportError:
            is_peft = False
        inner_lm = peft_lm.base_model.model if is_peft else peft_lm

        for path in pages:
            image = Image.open(path).convert("RGB")
            w, h = image.size

            batch = processor(
                batch_input_text=[self._prompt],
                batch_input_list_of_list_of_bboxes=[[]],
                batch_images=[image],
                padding=True,
                truncation=True,
                max_input_length_including_image_tokens=1024,
                max_output_length=1024,
                return_tensors="pt",
                dtype=model.dtype,
                device=self._device,
            )
            with torch.no_grad():
                image_features = model._encode_image(batch["pixel_values"])
                txt_embeds = inner_lm.get_input_embeddings()(batch["input_ids"])
                inputs_embeds, fused_attn = model._merge_input_ids_with_image_features(
                    image_features, txt_embeds
                )
                # ``use_cache=False`` sidesteps a bug in magiv3's
                # ``prepare_inputs_for_generation``: it dereferences
                # ``past_key_values[0][0].shape`` unconditionally, which
                # crashes on the first decoding step under transformers
                # 4.57 (past_key_values starts as an empty DynamicCache).
                # Turning off KV caching costs decode speed but avoids
                # editing the trust_remote_code module.
                gen = peft_lm.generate(
                    inputs_embeds=inputs_embeds,
                    attention_mask=fused_attn.to(inputs_embeds.dtype),
                    max_new_tokens=self.max_new_tokens,
                    num_beams=self.num_beams,
                    do_sample=False,
                    use_cache=False,
                )
            text = processor.tokenizer.batch_decode(gen, skip_special_tokens=False)[0]
            boxes = _parse_generation(text, (w, h), self._cat_map)
            boxes = self._postprocess(boxes)
            anns.append(Annotation(image=path.name, width=w, height=h, boxes=boxes))
        return anns

    def _postprocess(self, boxes: list[Box]) -> list[Box]:
        """Apply the configured post-processing chain.

        Order matters:
          1. text-in-balloon suppression (adapter mode only) — drops
             per-bubble text/balloon duplicates before NMS considers them.
          2. per-class NMS on every non-panel class — dedupes near-copies
             within the same class. Panels are left alone because NMS at
             any reasonable IoU threshold would merge adjacent panels.
        """
        from svr.detect.postprocess import nms_per_class, suppress_text_inside_balloon

        if self.adapter_dir is not None and self.text_in_balloon_suppression > 0.0:
            boxes = suppress_text_inside_balloon(
                boxes, containment_threshold=self.text_in_balloon_suppression
            )
        if self.nms_iou is not None:
            panels = [b for b in boxes if b.cls == "panel"]
            others = nms_per_class([b for b in boxes if b.cls != "panel"], self.nms_iou)
            boxes = panels + others
        return boxes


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
