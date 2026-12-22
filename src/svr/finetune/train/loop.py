"""Training loop for the magiv3 LoRA fine-tune.

Deliberately hand-rolled instead of pulling in HF ``Trainer``: our
forward pass isn't the one HF expects (we bypass the top-level
``forward`` to reach the language model's LM loss), and we want the
freedom to log arbitrary things to wandb without wrestling
``TrainingArguments``. The loop is small enough that this pays off.
"""

from __future__ import annotations

import math
import os
import time
from dataclasses import dataclass
from pathlib import Path

from svr.detect.magiv3_format import TUNED_PROMPT
from svr.finetune.train.dataset import (
    Manga109sDataset,
    Manga109sTrainConfig,
    load_samples,
    train_val_split,
)
from svr.finetune.train.model import (
    Magi3Collator,
    MagiV3ModelConfig,
    compute_loss,
    load_magiv3,
)


@dataclass
class TrainConfig:
    out_dir: Path
    epochs: int = 1
    batch_size: int = 1
    lr: float = 1e-4
    weight_decay: float = 0.0
    warmup_ratio: float = 0.03
    grad_accum_steps: int = 8       # effective batch = batch_size * grad_accum_steps
    log_every: int = 10             # steps between train-loss logs
    eval_every: int = 200           # steps between val-loss logs (0 disables)
    save_every: int = 0             # steps between checkpoints (0 = only at end)
    val_fraction: float = 0.02
    wandb_project: str = "smart-vanga-reader"
    wandb_run_name: str | None = None
    seed: int = 0
    # Detection eval — runs generation on labelled pages, scores under
    # --text-any + --balloon-any views, logs to wandb. Skipped if
    # eval_gt_dir is None. The v2 sweep proved val LM loss is a lossy
    # proxy for real detection quality — this closes the gap.
    eval_gt_dir: Path | None = None      # labelme dir (e.g. data/labels/mha/chapter-1)
    # Raw pages dir matching the GT (e.g. data/raw/mha/chapter-1).
    eval_pages_dir: Path | None = None
    eval_num_beams: int = 3
    # If True, run detection eval at every save_every checkpoint AND at
    # final. If False, only at final. Detection eval on ~10 pages costs
    # roughly 10-15 min at num_beams=3 on an A10G.
    eval_at_checkpoints: bool = True


def _init_wandb(
    train_cfg: TrainConfig, model_cfg: MagiV3ModelConfig, data_cfg: Manga109sTrainConfig
):
    """Best-effort wandb init. Returns the run or None.

    We don't gate on ``WANDB_API_KEY`` because wandb can pick up creds
    from ``~/.netrc`` (the default of ``wandb login``) or a machine
    config too — call ``wandb.init`` and let it decide. Any failure
    (missing creds, offline, project doesn't exist) falls back to a
    no-op run rather than crashing training.
    """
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
                "prompt": TUNED_PROMPT,
            },
        )
    except Exception as e:  # noqa: BLE001 — wandb.init surfaces many failure modes
        print(f"[wandb] init failed ({e.__class__.__name__}: {e}) — running without wandb.")
        return None


def _make_scheduler(optimizer, total_steps: int, warmup_ratio: float):
    """Linear warmup → cosine decay to 10% of peak."""
    import torch

    warmup = max(1, int(total_steps * warmup_ratio))

    def lr_lambda(step: int) -> float:
        if step < warmup:
            return step / warmup
        progress = (step - warmup) / max(1, total_steps - warmup)
        return 0.1 + 0.9 * 0.5 * (1 + math.cos(math.pi * progress))

    return torch.optim.lr_scheduler.LambdaLR(optimizer, lr_lambda)


def _iter_batches(dataset, collator, batch_size: int, shuffle: bool, seed: int):
    """Minimal, deterministic batcher that avoids a torch DataLoader worker.

    Florence-2's processor is single-threaded and PIL images don't
    parallelise across worker processes cheaply on macOS. A synchronous
    loop keeps the smoke test simple and the memory footprint predictable.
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


def run(
    data_cfg: Manga109sTrainConfig,
    model_cfg: MagiV3ModelConfig,
    train_cfg: TrainConfig,
) -> None:
    """End-to-end training loop. Logs to wandb if configured, saves the
    (LoRA) adapter + tokenizer + processor to ``train_cfg.out_dir``.
    """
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

    train_ds = Manga109sDataset(train_samples)
    val_ds = Manga109sDataset(val_samples) if val_samples else None

    print(f"[model] loading {model_cfg.model_id} (lora={model_cfg.lora})")
    model, processor, device, dtype = load_magiv3(model_cfg)
    print(f"[model] device={device} dtype={dtype}")

    collator = Magi3Collator(processor, dtype)

    trainable = [p for p in model.parameters() if p.requires_grad]
    n_trainable = sum(p.numel() for p in trainable)
    n_total = sum(p.numel() for p in model.parameters())
    print(f"[model] trainable={n_trainable/1e6:.1f}M / total={n_total/1e6:.1f}M")

    optimizer = torch.optim.AdamW(trainable, lr=train_cfg.lr, weight_decay=train_cfg.weight_decay)

    steps_per_epoch = max(
        1, math.ceil(len(train_ds) / (train_cfg.batch_size * train_cfg.grad_accum_steps))
    )
    total_steps = steps_per_epoch * train_cfg.epochs
    scheduler = _make_scheduler(optimizer, total_steps, train_cfg.warmup_ratio)

    run = _init_wandb(train_cfg, model_cfg, data_cfg)

    global_step = 0
    accum_loss = 0.0
    accum_count = 0
    model.train()
    t0 = time.time()

    for epoch in range(train_cfg.epochs):
        print(f"[train] epoch {epoch + 1}/{train_cfg.epochs}")
        optimizer.zero_grad(set_to_none=True)
        batches = _iter_batches(
            train_ds,
            collator,
            train_cfg.batch_size,
            shuffle=True,
            seed=train_cfg.seed + epoch,
        )
        for micro_step, batch in enumerate(batches, start=1):
            loss = compute_loss(model, batch, device)
            (loss / train_cfg.grad_accum_steps).backward()
            accum_loss += loss.item()
            accum_count += 1

            if micro_step % train_cfg.grad_accum_steps == 0:
                torch.nn.utils.clip_grad_norm_(trainable, max_norm=1.0)
                optimizer.step()
                scheduler.step()
                optimizer.zero_grad(set_to_none=True)
                global_step += 1

                if global_step % train_cfg.log_every == 0:
                    mean_loss = accum_loss / max(1, accum_count)
                    lr = scheduler.get_last_lr()[0]
                    elapsed = time.time() - t0
                    print(
                        f"[step {global_step}/{total_steps}] loss={mean_loss:.4f} "
                        f"lr={lr:.2e} elapsed={elapsed:.0f}s"
                    )
                    if run is not None:
                        run.log(
                            {"train/loss": mean_loss, "train/lr": lr, "epoch": epoch},
                            step=global_step,
                        )
                    accum_loss = 0.0
                    accum_count = 0

                if (
                    val_ds is not None
                    and train_cfg.eval_every
                    and global_step % train_cfg.eval_every == 0
                ):
                    _log_val_loss(model, val_ds, collator, device, global_step, run)

                if train_cfg.save_every and global_step % train_cfg.save_every == 0:
                    _save(model, processor, train_cfg.out_dir / f"step-{global_step}")
                    if train_cfg.eval_at_checkpoints:
                        _log_detection_eval(
                            model, processor, device, train_cfg, global_step, run
                        )

    _save(model, processor, train_cfg.out_dir / "final")

    if val_ds is not None:
        _log_val_loss(model, val_ds, collator, device, global_step, run, tag="val/loss_final")
    # Always run detection eval at the end (regardless of eval_at_checkpoints).
    # Uses a distinct "final/" tag prefix so it doesn't overwrite the last
    # per-checkpoint eval on the same wandb step.
    _log_detection_eval(
        model, processor, device, train_cfg, global_step, run, tag_prefix="final/"
    )
    if run is not None:
        run.finish()


def _run_detection_eval(
    model,
    processor,
    device,
    gt_dir: Path,
    pages_dir: Path,
    num_beams: int,
) -> dict[str, float]:
    """magi_v3-specific wiring around the model-agnostic eval driver.

    Delegates the actual match-and-score work to
    :func:`svr.eval.detection_eval.run_detection_eval`; all this
    function does is build a per-image ``predict_boxes`` closure that
    encapsulates magi_v3's fused-encoder forward pass. A future
    magi_v4 (or any other detector) trainer plugs in its own closure
    and gets the same wandb-loggable metric shape for free — nothing
    in the eval module changes.
    """
    from svr.detect.magi_v3 import ensure_can_generate, generate_boxes_for_page
    from svr.detect.magiv3_format import TUNED_CATEGORY_MAP, TUNED_PROMPT
    from svr.eval.detection_eval import run_detection_eval

    ensure_can_generate(model)
    model.eval()

    def predict_boxes(image):
        return generate_boxes_for_page(
            model, processor, device, image,
            prompt=TUNED_PROMPT, category_map=TUNED_CATEGORY_MAP,
            num_beams=num_beams,
        )

    try:
        return run_detection_eval(predict_boxes, gt_dir, pages_dir)
    finally:
        model.train()


def _log_detection_eval(model, processor, device, train_cfg, step, run, tag_prefix="") -> None:
    if train_cfg.eval_gt_dir is None or train_cfg.eval_pages_dir is None:
        return
    print(f"[det-eval step {step}] running on {train_cfg.eval_gt_dir}", flush=True)
    t0 = time.time()
    metrics = _run_detection_eval(
        model, processor, device,
        train_cfg.eval_gt_dir, train_cfg.eval_pages_dir,
        train_cfg.eval_num_beams,
    )
    if not metrics:
        return
    tag_prefixed = {f"{tag_prefix}{k}" if tag_prefix else k: v for k, v in metrics.items()}
    text_mAP = (
        tag_prefixed.get(f"{tag_prefix}eval/text_any/mAP")
        or metrics.get("eval/text_any/mAP")
    )
    balloon_mAP = (
        tag_prefixed.get(f"{tag_prefix}eval/balloon_any/mAP")
        or metrics.get("eval/balloon_any/mAP")
    )
    print(
        f"[det-eval step {step}] text-any mAP={text_mAP:.3f}  "
        f"balloon-any mAP={balloon_mAP:.3f}  ({time.time() - t0:.0f}s)",
        flush=True,
    )
    if run is not None:
        run.log(tag_prefixed, step=step)


def _log_val_loss(model, val_ds, collator, device, step: int, run, tag: str = "val/loss") -> None:
    import torch

    model.eval()
    losses: list[float] = []
    with torch.no_grad():
        for batch in _iter_batches(val_ds, collator, batch_size=1, shuffle=False, seed=0):
            losses.append(compute_loss(model, batch, device).item())
    model.train()
    if not losses:
        return
    mean = sum(losses) / len(losses)
    print(f"[val step {step}] mean_loss={mean:.4f} n={len(losses)}")
    if run is not None:
        run.log({tag: mean}, step=step)


def _save(model, processor, out_dir: Path) -> None:
    """Save the LoRA adapter, tokenizer/processor, and the shared embedding.

    Peft's ``save_pretrained`` only writes what's inside its adapter
    config — the shared embedding lives outside that scope (we
    unfreeze it directly, see model.py), so we serialise it separately
    as a plain torch state dict. The inference loader picks it up
    when present.
    """
    import torch

    out_dir.mkdir(parents=True, exist_ok=True)
    lm = getattr(model, "language_model", model)
    if hasattr(lm, "save_pretrained"):
        lm.save_pretrained(out_dir / "language_model")

    # Shared embedding — tied to encoder/decoder/lm_head via object
    # identity, so one tensor covers all three consumers.
    inner_lm = getattr(lm, "base_model", None)
    if inner_lm is not None and hasattr(inner_lm, "model"):
        shared = inner_lm.model.model.shared
        torch.save(shared.state_dict(), out_dir / "language_model" / "shared_embedding.pt")

    processor.save_pretrained(out_dir / "processor")
    print(f"[save] {out_dir}", flush=True)
