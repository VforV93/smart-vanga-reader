"""Training loop for the magi_v2_ultra fine-tune.

Hand-rolled loop (not HF ``Trainer``) so the shape mirrors
:mod:`svr.finetune.train.loop` — same wandb wiring, same
``run_detection_eval`` hook, same save convention. HF's built-in loss
lives inside ``ConditionalDetrForObjectDetection.forward`` so we don't
need a custom ``compute_loss`` here; passing ``labels=…`` yields a
scalar ``.loss`` ready for backprop.

DETR training recipe (matches the ConditionalDETR paper):

* AdamW with **backbone lr split** — the pretrained ResNet-50 gets
  ``lr / 10`` and the transformer + heads get the full ``lr``. Without
  this split the backbone catastrophically forgets its ImageNet
  features in the first few hundred steps.
* Cosine schedule with 3% linear warmup, decaying to 10% of peak.
* Grad clip at norm 0.1 (DETR-standard — tighter than the 1.0 magi_v3
  uses because DETR's Hungarian loss produces spikier gradients).
"""

from __future__ import annotations

import math
import os
import time
from dataclasses import dataclass
from pathlib import Path

from svr.finetune.train.magiv2_dataset import (
    MagiV2UltraCollator,
    MagiV2UltraDataConfig,
    MagiV2UltraDataset,
    load_samples,
    train_val_split,
)
from svr.finetune.train.magiv2_model import (
    MagiV2UltraModelConfig,
    load_magiv2_ultra,
)


@dataclass
class MagiV2UltraTrainConfig:
    out_dir: Path
    epochs: int = 10
    batch_size: int = 2
    lr: float = 1e-4
    backbone_lr_mult: float = 0.1  # backbone gets lr * this factor
    weight_decay: float = 1e-4
    warmup_ratio: float = 0.03
    grad_accum_steps: int = 4
    grad_clip_norm: float = 0.1
    log_every: int = 20
    eval_every: int = 500          # steps between val-loss logs (0 disables)
    save_every: int = 0            # steps between checkpoints (0 = only at end)
    val_fraction: float = 0.02
    wandb_project: str = "smart-vanga-reader"
    wandb_run_name: str | None = None
    seed: int = 0
    # Detection eval on a real LabelMe GT set — same driver magi_v3
    # uses so metrics are directly comparable across detectors.
    eval_gt_dir: Path | None = None
    eval_pages_dir: Path | None = None
    eval_at_checkpoints: bool = True
    # Detection post-processing at eval time. Only boxes above this
    # score threshold are emitted. 0.3 matches the roughly-middle
    # threshold Magi v2's processor uses across classes; the eval
    # driver's mAP curve is threshold-insensitive within a broad range.
    eval_score_threshold: float = 0.3


def _init_wandb(train_cfg: MagiV2UltraTrainConfig, model_cfg: MagiV2UltraModelConfig, data_cfg: MagiV2UltraDataConfig):
    """Best-effort wandb init. Mirrors :func:`svr.finetune.train.loop._init_wandb`."""
    if os.environ.get("WANDB_MODE") == "disabled":
        print("[wandb] disabled via WANDB_MODE=disabled.")
        return None
    try:
        import wandb
    except ImportError:
        print("[wandb] not installed — running without wandb.")
        return None
    try:
        return wandb.init(
            project=train_cfg.wandb_project,
            name=train_cfg.wandb_run_name,
            config={
                "model": model_cfg.__dict__,
                "train": train_cfg.__dict__,
                "data": {
                    k: str(v) if isinstance(v, Path) else v
                    for k, v in data_cfg.__dict__.items()
                },
                "family": "magi_v2_ultra",
            },
        )
    except Exception as e:  # noqa: BLE001
        print(f"[wandb] init failed ({e.__class__.__name__}: {e}) — running without wandb.")
        return None


def _make_scheduler(optimizer, total_steps: int, warmup_ratio: float):
    """Linear warmup → cosine decay to 10% of peak (same as loop.py)."""
    import torch

    warmup = max(1, int(total_steps * warmup_ratio))

    def lr_lambda(step: int) -> float:
        if step < warmup:
            return step / warmup
        progress = (step - warmup) / max(1, total_steps - warmup)
        return 0.1 + 0.9 * 0.5 * (1 + math.cos(math.pi * progress))

    return torch.optim.lr_scheduler.LambdaLR(optimizer, lr_lambda)


def _build_optimizer(model, lr: float, backbone_lr_mult: float, weight_decay: float):
    """AdamW with a lower lr on the backbone.

    HF's ``ConditionalDetrForObjectDetection`` stores the backbone under
    ``model.backbone`` (which contains the timm ResNet-50 wrapped in
    ``ConditionalDetrConvEncoder``). Everything else — encoder, decoder,
    query embeddings, class/bbox heads — trains at the full lr.
    """
    import torch

    backbone_params: list = []
    other_params: list = []
    for name, p in model.named_parameters():
        if not p.requires_grad:
            continue
        if ".backbone." in name or name.startswith("model.backbone."):
            backbone_params.append(p)
        else:
            other_params.append(p)

    param_groups = [
        {"params": other_params, "lr": lr},
        {"params": backbone_params, "lr": lr * backbone_lr_mult},
    ]
    return torch.optim.AdamW(param_groups, weight_decay=weight_decay)


def _iter_batches(dataset, collator, batch_size: int, shuffle: bool, seed: int):
    """Minimal synchronous batcher. Same pattern as loop.py — no worker
    process, keeps memory + determinism predictable.
    """
    import torch

    order = list(range(len(dataset)))
    if shuffle:
        g = torch.Generator().manual_seed(seed)
        order = [order[i] for i in torch.randperm(len(order), generator=g).tolist()]
    for start in range(0, len(order), batch_size):
        chunk = [dataset[order[i]] for i in order[start : start + batch_size]]
        if not chunk:
            continue
        yield collator(chunk)


def _move_batch(batch: dict, device, dtype):
    import torch

    out = {
        "pixel_values": batch["pixel_values"].to(device=device, dtype=dtype),
        "pixel_mask": batch["pixel_mask"].to(device=device),
        "labels": [
            {k: v.to(device=device) for k, v in lab.items()} for lab in batch["labels"]
        ],
    }
    return out


def _compute_loss(model, batch: dict, device, dtype):
    """HF ConditionalDETR returns ``.loss`` when ``labels`` is passed."""
    out = model(**_move_batch(batch, device, dtype))
    return out.loss


def run(
    data_cfg: MagiV2UltraDataConfig,
    model_cfg: MagiV2UltraModelConfig,
    train_cfg: MagiV2UltraTrainConfig,
) -> None:
    import torch

    train_cfg.out_dir.mkdir(parents=True, exist_ok=True)

    print(f"[data] loading samples from {data_cfg.data_root}")
    samples = load_samples(data_cfg)
    print(f"[data] {len(samples)} pages with supervised boxes")
    if not samples:
        raise RuntimeError("no samples to train on — check --data-root")

    train_samples, val_samples = train_val_split(
        samples, train_cfg.val_fraction, train_cfg.seed
    )
    print(f"[data] train={len(train_samples)} val={len(val_samples)}")

    train_ds = MagiV2UltraDataset(train_samples)
    val_ds = MagiV2UltraDataset(val_samples) if val_samples else None

    print(f"[model] building magi_v2_ultra from {model_cfg.magi_v2_id}")
    model, image_processor, device, dtype = load_magiv2_ultra(model_cfg)
    print(f"[model] device={device} dtype={dtype} num_queries={model_cfg.num_queries}")

    collator = MagiV2UltraCollator(image_processor)

    n_trainable = sum(p.numel() for p in model.parameters() if p.requires_grad)
    n_total = sum(p.numel() for p in model.parameters())
    print(f"[model] trainable={n_trainable/1e6:.1f}M / total={n_total/1e6:.1f}M")

    optimizer = _build_optimizer(
        model, train_cfg.lr, train_cfg.backbone_lr_mult, train_cfg.weight_decay
    )

    steps_per_epoch = max(
        1, math.ceil(len(train_ds) / (train_cfg.batch_size * train_cfg.grad_accum_steps))
    )
    total_steps = steps_per_epoch * train_cfg.epochs
    scheduler = _make_scheduler(optimizer, total_steps, train_cfg.warmup_ratio)

    run_ = _init_wandb(train_cfg, model_cfg, data_cfg)

    global_step = 0
    accum_loss = 0.0
    accum_count = 0
    model.train()
    t0 = time.time()

    for epoch in range(train_cfg.epochs):
        print(f"[train] epoch {epoch + 1}/{train_cfg.epochs}")
        micro_step = 0
        optimizer.zero_grad(set_to_none=True)
        for batch in _iter_batches(
            train_ds,
            collator,
            train_cfg.batch_size,
            shuffle=True,
            seed=train_cfg.seed + epoch,
        ):
            loss = _compute_loss(model, batch, device, dtype)
            (loss / train_cfg.grad_accum_steps).backward()
            accum_loss += loss.item()
            accum_count += 1
            micro_step += 1

            if micro_step % train_cfg.grad_accum_steps == 0:
                torch.nn.utils.clip_grad_norm_(
                    (p for p in model.parameters() if p.requires_grad),
                    max_norm=train_cfg.grad_clip_norm,
                )
                optimizer.step()
                scheduler.step()
                optimizer.zero_grad(set_to_none=True)
                global_step += 1

                if global_step % train_cfg.log_every == 0:
                    mean_loss = accum_loss / max(1, accum_count)
                    lrs = [pg["lr"] for pg in optimizer.param_groups]
                    elapsed = time.time() - t0
                    print(
                        f"[step {global_step}/{total_steps}] loss={mean_loss:.4f} "
                        f"lr={lrs[0]:.2e}/backbone={lrs[1]:.2e} elapsed={elapsed:.0f}s"
                    )
                    if run_ is not None:
                        run_.log(
                            {
                                "train/loss": mean_loss,
                                "train/lr": lrs[0],
                                "train/backbone_lr": lrs[1],
                                "epoch": epoch,
                            },
                            step=global_step,
                        )
                    accum_loss = 0.0
                    accum_count = 0

                if (
                    val_ds is not None
                    and train_cfg.eval_every
                    and global_step % train_cfg.eval_every == 0
                ):
                    _log_val_loss(model, val_ds, collator, device, dtype, global_step, run_)

                if train_cfg.save_every and global_step % train_cfg.save_every == 0:
                    _save(
                        model, image_processor,
                        train_cfg.out_dir / f"step-{global_step}",
                        model_cfg=model_cfg, train_cfg=train_cfg, data_cfg=data_cfg,
                        global_step=global_step, wandb_run=run_,
                    )
                    if train_cfg.eval_at_checkpoints:
                        _log_detection_eval(
                            model, image_processor, device, train_cfg, global_step, run_
                        )

    _save(
        model, image_processor, train_cfg.out_dir / "final",
        model_cfg=model_cfg, train_cfg=train_cfg, data_cfg=data_cfg,
        global_step=global_step, wandb_run=run_,
    )

    if val_ds is not None:
        _log_val_loss(
            model, val_ds, collator, device, dtype, global_step, run_, tag="val/loss_final"
        )
    _log_detection_eval(
        model, image_processor, device, train_cfg, global_step, run_, tag_prefix="final/"
    )
    if run_ is not None:
        run_.finish()


def _log_val_loss(
    model, val_ds, collator, device, dtype, step: int, run_, tag: str = "val/loss"
) -> None:
    import torch

    model.eval()
    losses: list[float] = []
    with torch.no_grad():
        for batch in _iter_batches(val_ds, collator, batch_size=1, shuffle=False, seed=0):
            losses.append(_compute_loss(model, batch, device, dtype).item())
    model.train()
    if not losses:
        return
    mean = sum(losses) / len(losses)
    print(f"[val step {step}] mean_loss={mean:.4f} n={len(losses)}")
    if run_ is not None:
        run_.log({tag: mean}, step=step)


def _run_detection_eval(
    model,
    image_processor,
    device,
    gt_dir: Path,
    pages_dir: Path,
    score_threshold: float,
) -> dict[str, float]:
    """magi_v2_ultra-specific wiring around the model-agnostic eval driver.

    Same pattern as :func:`svr.finetune.train.loop._run_detection_eval`:
    build a per-image closure that runs the model + image processor +
    HF's ``post_process_object_detection`` and hand it to
    :func:`run_detection_eval`.
    """
    import torch

    from svr.core.schema import Box
    from svr.detect.magi_v2_ultra import _hf_output_to_boxes
    from svr.eval.detection_eval import run_detection_eval

    model.eval()

    def predict_boxes(image) -> list[Box]:
        with torch.no_grad():
            proc = image_processor(images=[image], return_tensors="pt")
            proc = {k: v.to(device) for k, v in proc.items()}
            out = model(**proc)
            target_sizes = torch.tensor([[image.size[1], image.size[0]]], device=device)
            post = image_processor.post_process_object_detection(
                out, threshold=score_threshold, target_sizes=target_sizes
            )[0]
        return _hf_output_to_boxes(post, model.config.id2label)

    try:
        return run_detection_eval(predict_boxes, gt_dir, pages_dir)
    finally:
        model.train()


def _log_detection_eval(
    model, image_processor, device, train_cfg, step, run_, tag_prefix=""
) -> None:
    if train_cfg.eval_gt_dir is None or train_cfg.eval_pages_dir is None:
        return
    print(f"[det-eval step {step}] running on {train_cfg.eval_gt_dir}", flush=True)
    t0 = time.time()
    metrics = _run_detection_eval(
        model,
        image_processor,
        device,
        train_cfg.eval_gt_dir,
        train_cfg.eval_pages_dir,
        train_cfg.eval_score_threshold,
    )
    if not metrics:
        return
    tag_prefixed = {f"{tag_prefix}{k}" if tag_prefix else k: v for k, v in metrics.items()}
    text_mAP = tag_prefixed.get(f"{tag_prefix}eval/text_any/mAP") or metrics.get("eval/text_any/mAP")
    balloon_mAP = tag_prefixed.get(f"{tag_prefix}eval/balloon_any/mAP") or metrics.get("eval/balloon_any/mAP")
    print(
        f"[det-eval step {step}] text-any mAP={text_mAP:.3f}  "
        f"balloon-any mAP={balloon_mAP:.3f}  ({time.time() - t0:.0f}s)",
        flush=True,
    )
    if run_ is not None:
        run_.log(tag_prefixed, step=step)


def _save(
    model, image_processor, out_dir: Path,
    *,
    model_cfg: MagiV2UltraModelConfig | None = None,
    train_cfg: MagiV2UltraTrainConfig | None = None,
    data_cfg: MagiV2UltraDataConfig | None = None,
    global_step: int | None = None,
    wandb_run=None,
) -> None:
    """HF-native save + a co-located ``training_config.json``.

    The inference adapter (:class:`svr.detect.magi_v2_ultra.MagiV2UltraPredictor`)
    reloads via ``ConditionalDetrForObjectDetection.from_pretrained`` — so
    layout must be a standard HF save directory (config.json + model.safetensors).

    ``training_config.json`` sits next to the HF files with a full-fidelity
    dump of the three cfg dataclasses, the git commit hash, and the wandb run
    URL. Everything you need to audit or reproduce this checkpoint without
    grepping through server logs. Absent kwargs are simply omitted from the
    JSON — older callers that didn't pass configs still work.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    model.save_pretrained(out_dir)
    image_processor.save_pretrained(out_dir)
    if any(cfg is not None for cfg in (model_cfg, train_cfg, data_cfg)):
        _write_training_config(
            out_dir,
            model_cfg=model_cfg, train_cfg=train_cfg, data_cfg=data_cfg,
            global_step=global_step, wandb_run=wandb_run,
        )
    print(f"[save] {out_dir}", flush=True)


def _write_training_config(
    out_dir: Path,
    *,
    model_cfg: MagiV2UltraModelConfig | None,
    train_cfg: MagiV2UltraTrainConfig | None,
    data_cfg: MagiV2UltraDataConfig | None,
    global_step: int | None,
    wandb_run,
) -> None:
    """Serialise cfg + git + wandb metadata as ``training_config.json``."""
    import json
    import subprocess
    from datetime import datetime, timezone

    def _sanitize(value):
        """Recursively convert Paths / dataclasses into JSON-friendly types."""
        from dataclasses import asdict, is_dataclass
        if isinstance(value, Path):
            return str(value)
        if is_dataclass(value) and not isinstance(value, type):
            return _sanitize(asdict(value))
        if isinstance(value, dict):
            return {k: _sanitize(v) for k, v in value.items()}
        if isinstance(value, list | tuple):
            return [_sanitize(v) for v in value]
        return value

    def _git(*args):
        try:
            return subprocess.check_output(
                ["git", *args], stderr=subprocess.DEVNULL, text=True
            ).strip()
        except Exception:  # noqa: BLE001 — best-effort; missing git isn't fatal
            return None

    payload: dict = {
        "family": "magi_v2_ultra",
        "checkpoint_name": out_dir.name,
        "global_step": global_step,
        "saved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "git": {
            "commit": _git("rev-parse", "HEAD"),
            "branch": _git("rev-parse", "--abbrev-ref", "HEAD"),
            "dirty": bool(_git("status", "--porcelain")) if _git("status", "--porcelain") is not None else None,
        },
    }
    if model_cfg is not None:
        payload["model"] = _sanitize(model_cfg)
    if train_cfg is not None:
        payload["train"] = _sanitize(train_cfg)
    if data_cfg is not None:
        payload["data"] = _sanitize(data_cfg)
    if wandb_run is not None:
        try:
            payload["wandb"] = {
                "project": wandb_run.project,
                "entity": wandb_run.entity,
                "run_id": wandb_run.id,
                "run_name": wandb_run.name,
                "url": wandb_run.get_url(),
            }
        except Exception:  # noqa: BLE001 — wandb may be a no-op stub
            pass

    (out_dir / "training_config.json").write_text(json.dumps(payload, indent=2))
