"""magiv3 loading, new-token registration, LoRA wiring, and collation.

Kept in one file because the collator needs the processor, the
processor needs the extended tokenizer, and the LoRA config needs to
know which module names live inside magiv3's language model. Splitting
these across files invites drift and doesn't buy us clarity.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from svr.detect.magiv3_format import TUNED_PROMPT, ensure_special_tokens
from svr.finetune.train.format import build_target


@dataclass
class MagiV3ModelConfig:
    model_id: str = "ragavsachdeva/magiv3"
    device: str = "auto"          # "auto" -> cuda > mps > cpu
    dtype: str = "auto"           # "auto" -> fp16 on cuda, fp32 elsewhere
    lora: bool = True             # if False, full fine-tune (needs a big GPU)
    lora_r: int = 16
    lora_alpha: int = 32
    lora_dropout: float = 0.05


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


def load_magiv3(cfg: MagiV3ModelConfig) -> tuple[Any, Any, Any, Any]:
    """Load magiv3, extend the tokenizer with our new tags, apply LoRA.

    Returns ``(model, processor, device, dtype)``. The model is already
    on the target device and — if ``lora=True`` — wrapped in a
    ``PeftModel`` whose only trainable parameters are the LoRA deltas
    plus the newly-added token embeddings.
    """
    import torch
    from transformers import AutoModel, AutoProcessor

    device = _resolve_device(cfg.device)
    dtype = _resolve_dtype(cfg.dtype, device)

    processor = AutoProcessor.from_pretrained(cfg.model_id, trust_remote_code=True)
    # ``attn_implementation="eager"`` sidesteps a transformers>=4.57 check
    # (``_supports_sdpa`` attribute) that magiv3's trust_remote_code module
    # doesn't declare — with SDPA left on, model init crashes before any
    # weights are loaded.
    model = AutoModel.from_pretrained(
        cfg.model_id,
        trust_remote_code=True,
        torch_dtype=dtype,
        attn_implementation="eager",
    )

    added = ensure_special_tokens(processor.tokenizer)
    if added:
        # Both encoder & decoder embeddings live inside language_model.
        model.language_model.resize_token_embeddings(len(processor.tokenizer))

    # magiv3's trust_remote_code encoder references ``_gradient_checkpointing_func``
    # unconditionally in its forward pass; transformers>=4.57 only attaches
    # that attribute when checkpointing is explicitly enabled. Disable
    # checkpointing here so the attribute is never read. Costs a bit of
    # activation memory — worth it for a working fine-tune.
    if hasattr(model.language_model, "gradient_checkpointing_disable"):
        model.language_model.gradient_checkpointing_disable()

    model = model.to(device)

    if cfg.lora:
        from peft import LoraConfig, get_peft_model

        # Freeze everything on the outer magiv3 wrapper except language_model.
        # LoRA only wraps language_model; the vision tower (DaViT ~450M),
        # image_projection, and the character/text association heads
        # (text_character_matching_head etc.) all default to trainable
        # and would silently balloon the trainable count if left alone.
        # We don't train on association labels here, so freezing is safe.
        for name, p in model.named_parameters():
            if not name.startswith("language_model."):
                p.requires_grad_(False)

        # Target the language model's Q/K/V/O projections. That's the
        # smallest surgery that meaningfully changes generation behaviour
        # for a BART-style decoder. Do NOT use `modules_to_save=["shared"]`:
        # peft wraps `model.shared` in a copy, but BART's
        # encoder.embed_tokens / decoder.embed_tokens / lm_head are
        # bound at init to the original object and are not rewired to
        # the wrapper. Result: only encoder input embeddings receive
        # gradient; target-token (decoder + lm_head) embeddings never
        # move — which we observed empirically in v1 (new class tags
        # never learned to emit).
        lora_cfg = LoraConfig(
            r=cfg.lora_r,
            lora_alpha=cfg.lora_alpha,
            lora_dropout=cfg.lora_dropout,
            bias="none",
            target_modules=["q_proj", "k_proj", "v_proj", "out_proj"],
        )
        model.language_model = get_peft_model(model.language_model, lora_cfg)

        # Manually unfreeze the shared embedding — it stays tied to all
        # three consumers via Python object identity, so gradients from
        # encoder, decoder, and lm_head all sum into shared.weight.grad
        # the way BART intends. Costs 52M trainable params but is the
        # only reliable way to train the new class-tag rows.
        inner_lm = model.language_model.base_model.model
        inner_lm.model.shared.weight.requires_grad_(True)

    return model, processor, device, dtype


class Magi3Collator:
    """Assembles a training batch from raw ``{image, boxes}`` samples.

    Runs magiv3's processor over the batch to produce token IDs +
    pixel_values + decoder targets (with ``pad_token_id`` masked to
    ``-100`` for the loss). The training step also needs the fused
    encoder inputs (image features merged with prompt embeddings), so
    those are computed on the fly inside ``training_step`` rather than
    here — this keeps the collator model-agnostic.
    """

    def __init__(self, processor, dtype, prompt: str = TUNED_PROMPT) -> None:
        self.processor = processor
        self.dtype = dtype
        self.prompt = prompt

    def __call__(self, batch: list[dict]) -> dict:
        images = [ex["image"] for ex in batch]
        target_texts: list[str] = []
        target_boxes: list[list[list[tuple[float, float, float, float]]]] = []
        for ex in batch:
            text, per_ph = build_target(ex["boxes"])
            target_texts.append(text)
            target_boxes.append(per_ph)
        # magiv3's processor requires ``input_list_of_list_of_bboxes`` for
        # both input and output slots even when we don't use input bboxes.
        return self.processor(
            batch_input_text=[self.prompt] * len(images),
            batch_input_list_of_list_of_bboxes=[[] for _ in images],
            batch_output_text=target_texts,
            batch_output_list_of_list_of_bboxes=target_boxes,
            batch_images=images,
            padding=True,
            truncation=True,
            max_input_length_including_image_tokens=1024,
            max_output_length=1024,
            return_tensors="pt",
            dtype=self.dtype,
        )


def compute_loss(model, batch: dict, device) -> Any:
    """Forward pass returning a scalar LM loss tensor.

    magiv3's top-level ``forward`` returns association matrices, not an
    LM loss (see the module docstring). We reproduce its inputs-embed
    merge (image features + prompt tokens) then call
    ``language_model(..., labels=...)`` directly to get standard
    encoder-decoder cross-entropy.
    """
    import torch

    pixel_values = batch["pixel_values"].to(device)
    input_ids = batch["input_ids"].to(device)
    attention_mask = batch["attention_mask"].to(device)
    decoder_input_ids = batch["decoder_input_ids"].to(device)
    decoder_attention_mask = batch["decoder_attention_mask"].to(device)
    labels = batch["labels"].to(device)

    # Unwrap the LoRA-wrapped language_model to reach magiv3's private
    # image-feature merger, which lives on the outer Florence-2 model.
    peft_lm = getattr(model, "language_model", model)
    base_model = getattr(peft_lm, "base_model", None)
    inner_lm = base_model.model if base_model is not None else peft_lm

    image_features = model._encode_image(pixel_values)
    txt_embeds = inner_lm.get_input_embeddings()(input_ids)
    inputs_embeds, fused_attn = model._merge_input_ids_with_image_features(
        image_features, txt_embeds
    )

    out = peft_lm(
        inputs_embeds=inputs_embeds,
        attention_mask=fused_attn.to(inputs_embeds.dtype),
        decoder_input_ids=decoder_input_ids,
        decoder_attention_mask=decoder_attention_mask,
        labels=labels,
    )
    return out.loss
