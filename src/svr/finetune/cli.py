"""svr-finetune: prepare third-party datasets for the detector fine-tune."""

from __future__ import annotations

import argparse
from pathlib import Path


def _add_manga109s(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser(
        "manga109s",
        help="Convert an extracted Manga109-s release into SVR Annotation JSONs.",
    )
    p.add_argument(
        "--root", type=Path, required=True,
        help="Extracted Manga109-s directory (contains images/, annotations/, ...).",
    )
    p.add_argument(
        "--out", type=Path, required=True,
        help="Destination for labels/ and (optionally) images/ symlinks.",
    )
    p.add_argument(
        "--ann-dir", default="annotations",
        help="Annotation subfolder (pin to annotations.v2021.12.30 to reproduce older results).",
    )
    p.add_argument(
        "--no-coo", action="store_true",
        help="Skip the annotations_COO/ SFX layer.",
    )
    p.add_argument(
        "--books", nargs="+", default=None,
        help="Restrict to these book names (default: every book in books.txt).",
    )
    p.add_argument(
        "--no-symlink-images", action="store_true",
        help="Skip mirroring page images into <out>/images/ as symlinks.",
    )
    p.add_argument(
        "--limit-pages-per-book", type=int, default=None,
        help="Emit at most this many pages per book (quick smoke tests).",
    )


def _add_ms92(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser(
        "ms92",
        help="Overlay MS92 balloon-region boxes onto a completed Manga109-s prep.",
    )
    p.add_argument("--root", type=Path, required=True, help="MS92 repo checkout.")
    p.add_argument(
        "--manga109-out", type=Path, default=None,
        help=(
            "Output dir of a completed `svr-finetune prepare manga109s` run. "
            "If set, only emit balloons for pages whose upstream JSON exists."
        ),
    )
    p.add_argument("--out", type=Path, required=True, help="Destination for balloon JSONs.")
    p.add_argument(
        "--books", nargs="+", default=None,
        help="Restrict to these book names (default: every jsons/*.json in MS92).",
    )


def _add_train(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser(
        "train",
        help="LoRA fine-tune magiv3 on the prepared Manga109-s (+ optional MS92) corpus.",
    )
    # Data
    p.add_argument(
        "--data-root", type=Path, required=True,
        help="Output dir of `svr-finetune prepare manga109s` (contains labels/ + images/).",
    )
    p.add_argument(
        "--ms92-root", type=Path, default=None,
        help="Optional MS92 balloon overlay (output dir of `svr-finetune prepare ms92`).",
    )
    p.add_argument(
        "--limit", type=int, default=None,
        help="Cap the sample count (smoke tests).",
    )
    p.add_argument(
        "--val-fraction", type=float, default=0.02,
        help="Fraction of samples held out for validation loss.",
    )
    # Model
    p.add_argument("--model-id", default="ragavsachdeva/magiv3")
    p.add_argument("--device", default="auto", choices=["auto", "cuda", "mps", "cpu"])
    p.add_argument("--dtype", default="auto", choices=["auto", "fp16", "bf16", "fp32"])
    p.add_argument(
        "--full-finetune", action="store_true",
        help="Disable LoRA and train the full language model (needs a big GPU).",
    )
    p.add_argument("--lora-r", type=int, default=16)
    p.add_argument("--lora-alpha", type=int, default=32)
    p.add_argument("--lora-dropout", type=float, default=0.05)
    # Optim
    p.add_argument("--epochs", type=int, default=1)
    p.add_argument("--batch-size", type=int, default=1)
    p.add_argument("--grad-accum-steps", type=int, default=8)
    p.add_argument("--lr", type=float, default=1e-4)
    p.add_argument("--weight-decay", type=float, default=0.0)
    p.add_argument("--warmup-ratio", type=float, default=0.03)
    p.add_argument("--seed", type=int, default=0)
    # Loop
    p.add_argument("--out-dir", type=Path, required=True)
    p.add_argument("--log-every", type=int, default=10)
    p.add_argument("--eval-every", type=int, default=200)
    p.add_argument("--save-every", type=int, default=0)
    # wandb
    p.add_argument("--wandb-project", default="smart-vanga-reader")
    p.add_argument("--wandb-run-name", default=None)
    # Detection eval — real mAP against a labelled set, logged to wandb.
    # Skipped when --eval-gt-dir is omitted.
    p.add_argument(
        "--eval-gt-dir", type=Path, default=None,
        help=(
            "Directory of LabelMe JSON ground truth (e.g. data/labels/mha/chapter-1). "
            "When set, the trainer runs detection inference + svr-eval on this set "
            "at every checkpoint save + at final, and logs per-class P/R/AP under "
            "eval/text_any/* and eval/balloon_any/* to wandb."
        ),
    )
    p.add_argument(
        "--eval-pages-dir", type=Path, default=None,
        help="Raw page images matching --eval-gt-dir (e.g. data/raw/mha/chapter-1).",
    )
    p.add_argument(
        "--eval-num-beams", type=int, default=3,
        help="Beam width for detection-eval generation (default 3, matches production).",
    )
    p.add_argument(
        "--no-eval-at-checkpoints", action="store_true",
        help=(
            "Skip detection eval at every save_every checkpoint. Still runs once at final. "
            "Set this when save_every is small and each eval would meaningfully slow training."
        ),
    )


def _add_train_magiv2(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser(
        "train-magiv2",
        help=(
            "Full fine-tune magi_v2_ultra: extract Magi v2's ConditionalDETR "
            "with 7 classes (adds face/balloon/sfx to native 4), train on the "
            "prepared Manga109-s + MS92 corpus, save HF-native weights."
        ),
    )
    # Data — one primary corpus + any number of extras, all unioned at load
    # time. Batches shuffle across the full union so training mixes corpora
    # instead of walking them in sequence (avoids catastrophic forgetting).
    p.add_argument("--data-root", type=Path, required=True,
                   help="Primary corpus root (labels/ + images/). "
                        "Typically output of `svr-finetune prepare manga109s`.")
    p.add_argument("--ms92-root", type=Path, default=None,
                   help="MS92 balloon overlay for the PRIMARY corpus.")
    p.add_argument("--tail-overlay-root", type=Path, default=None,
                   help="Tail overlay for the PRIMARY corpus (from `svr-labeler corpus "
                        "--tails-only` or scripts/generate_tail_pseudolabels.py). If it "
                        "covers only some pages, add --unlabelled-class tail.")
    p.add_argument("--unlabelled-class", action="append", default=[],
                   help="Class the PRIMARY corpus never annotated; its pages are left "
                        "out of that class's loss. Repeatable. Use `tail` for Manga109-s; "
                        "pages --tail-overlay-root covers still teach tails.")
    p.add_argument(
        "--extra-data-root", type=Path, action="append", default=[],
        help="Additional corpus root to union with the primary one. Repeatable "
             "(e.g. --extra-data-root data/finetune/pseudo-western-curated). "
             "Each extra can carry its own tail overlay via a parallel "
             "--extra-tail-overlay-root; MS92 does not apply to non-Manga109 "
             "corpora and is intentionally not exposed per-extra.",
    )
    p.add_argument(
        "--extra-tail-overlay-root", type=Path, action="append", default=[],
        help="Tail overlay for the extra corpus at the same list position. "
             "If fewer are passed than --extra-data-root, later extras get no "
             "tail overlay.",
    )
    p.add_argument("--limit", type=int, default=None, help="Cap sample count (smoke tests).")
    p.add_argument("--val-fraction", type=float, default=0.02)
    # Model
    p.add_argument("--magi-v2-id", default="ragavsachdeva/magiv2")
    p.add_argument("--device", default="auto", choices=["auto", "cuda", "mps", "cpu"])
    p.add_argument("--dtype", default="auto", choices=["auto", "fp16", "bf16", "fp32"])
    p.add_argument("--num-queries", type=int, default=305,
                   help="Object queries. Default 305 = Magi v2's native value.")
    # Optim
    p.add_argument("--epochs", type=int, default=10)
    p.add_argument("--batch-size", type=int, default=2)
    p.add_argument("--grad-accum-steps", type=int, default=4)
    p.add_argument("--lr", type=float, default=1e-4)
    p.add_argument("--backbone-lr-mult", type=float, default=0.1,
                   help="Backbone lr = lr * this. 0.1 = DETR paper default.")
    p.add_argument("--weight-decay", type=float, default=1e-4)
    p.add_argument("--warmup-ratio", type=float, default=0.03)
    p.add_argument("--grad-clip-norm", type=float, default=0.1)
    p.add_argument("--seed", type=int, default=0)
    # Loop
    p.add_argument("--out-dir", type=Path, required=True)
    p.add_argument("--log-every", type=int, default=20)
    p.add_argument("--eval-every", type=int, default=500)
    p.add_argument("--save-every", type=int, default=0)
    # wandb
    p.add_argument("--wandb-project", default="smart-vanga-reader")
    p.add_argument("--wandb-run-name", default=None)
    # Detection eval — mirrors the magi_v3 train subcommand.
    p.add_argument("--eval-gt-dir", type=Path, default=None,
                   help="LabelMe GT dir; enables detection eval at checkpoints + final.")
    p.add_argument("--eval-pages-dir", type=Path, default=None,
                   help="Raw page images matching --eval-gt-dir.")
    p.add_argument("--eval-score-threshold", type=float, default=0.3)
    p.add_argument("--no-eval-at-checkpoints", action="store_true",
                   help="Skip detection eval at every save_every checkpoint (still runs at final).")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Prepare and fine-tune manga detectors.")
    root = parser.add_subparsers(dest="cmd", required=True)

    prep = root.add_parser("prepare", help="Convert a raw dataset into SVR Annotation JSONs.")
    prep_sub = prep.add_subparsers(dest="dataset", required=True)
    _add_manga109s(prep_sub)
    _add_ms92(prep_sub)

    _add_train(root)
    _add_train_magiv2(root)

    args = parser.parse_args(argv)

    if args.cmd == "prepare" and args.dataset == "manga109s":
        from svr.finetune.prepare.manga109s import Manga109sConfig, prepare

        cfg = Manga109sConfig(
            root=args.root,
            out=args.out,
            ann_dir=args.ann_dir,
            coo_dir=None if args.no_coo else "annotations_COO",
            books=args.books,
            symlink_images=not args.no_symlink_images,
            limit_pages_per_book=args.limit_pages_per_book,
        )
        counts = prepare(cfg)
        print(
            f"manga109s: {counts['books']} books, {counts['pages']} pages, "
            f"{counts['boxes']} boxes (missing images: {counts['missing_images']})"
        )
        return 0

    if args.cmd == "prepare" and args.dataset == "ms92":
        from svr.finetune.prepare.ms92 import MS92Config, prepare

        cfg = MS92Config(
            root=args.root,
            manga109_out=args.manga109_out,
            out=args.out,
            books=args.books,
        )
        counts = prepare(cfg)
        print(f"ms92: {counts}")
        return 0

    if args.cmd == "train":
        from svr.finetune.train.dataset import Manga109sTrainConfig
        from svr.finetune.train.loop import TrainConfig, run
        from svr.finetune.train.model import MagiV3ModelConfig

        data_cfg = Manga109sTrainConfig(
            data_root=args.data_root,
            ms92_root=args.ms92_root,
            limit=args.limit,
            seed=args.seed,
        )
        model_cfg = MagiV3ModelConfig(
            model_id=args.model_id,
            device=args.device,
            dtype=args.dtype,
            lora=not args.full_finetune,
            lora_r=args.lora_r,
            lora_alpha=args.lora_alpha,
            lora_dropout=args.lora_dropout,
        )
        train_cfg = TrainConfig(
            out_dir=args.out_dir,
            epochs=args.epochs,
            batch_size=args.batch_size,
            grad_accum_steps=args.grad_accum_steps,
            lr=args.lr,
            weight_decay=args.weight_decay,
            warmup_ratio=args.warmup_ratio,
            val_fraction=args.val_fraction,
            log_every=args.log_every,
            eval_every=args.eval_every,
            save_every=args.save_every,
            wandb_project=args.wandb_project,
            wandb_run_name=args.wandb_run_name,
            seed=args.seed,
            eval_gt_dir=args.eval_gt_dir,
            eval_pages_dir=args.eval_pages_dir,
            eval_num_beams=args.eval_num_beams,
            eval_at_checkpoints=not args.no_eval_at_checkpoints,
        )
        run(data_cfg, model_cfg, train_cfg)
        return 0

    if args.cmd == "train-magiv2":
        from svr.finetune.train.magiv2_dataset import (
            CorpusSpec,
            MagiV2UltraDataConfig,
        )
        from svr.finetune.train.magiv2_loop import MagiV2UltraTrainConfig, run
        from svr.finetune.train.magiv2_model import MagiV2UltraModelConfig

        # Primary corpus + one CorpusSpec per --extra-data-root, matched
        # positionally to --extra-tail-overlay-root. MS92 balloon overlays
        # are only meaningful on Manga109 (the extras are typically Western
        # magi_v3 pseudo-labels that already emit balloon directly), so we
        # attach ms92 to the primary corpus only.
        corpora = [
            CorpusSpec(
                data_root=args.data_root,
                ms92_root=args.ms92_root,
                tail_overlay_root=args.tail_overlay_root,
                unlabelled_classes=tuple(args.unlabelled_class),
            )
        ]
        for i, extra in enumerate(args.extra_data_root):
            tail = (
                args.extra_tail_overlay_root[i]
                if i < len(args.extra_tail_overlay_root)
                else None
            )
            corpora.append(CorpusSpec(data_root=extra, tail_overlay_root=tail))

        data_cfg = MagiV2UltraDataConfig(
            corpora=corpora,
            limit=args.limit,
            seed=args.seed,
        )
        model_cfg = MagiV2UltraModelConfig(
            magi_v2_id=args.magi_v2_id,
            device=args.device,
            dtype=args.dtype,
            num_queries=args.num_queries,
        )
        train_cfg = MagiV2UltraTrainConfig(
            out_dir=args.out_dir,
            epochs=args.epochs,
            batch_size=args.batch_size,
            grad_accum_steps=args.grad_accum_steps,
            lr=args.lr,
            backbone_lr_mult=args.backbone_lr_mult,
            weight_decay=args.weight_decay,
            warmup_ratio=args.warmup_ratio,
            grad_clip_norm=args.grad_clip_norm,
            val_fraction=args.val_fraction,
            log_every=args.log_every,
            eval_every=args.eval_every,
            save_every=args.save_every,
            wandb_project=args.wandb_project,
            wandb_run_name=args.wandb_run_name,
            seed=args.seed,
            eval_gt_dir=args.eval_gt_dir,
            eval_pages_dir=args.eval_pages_dir,
            eval_at_checkpoints=not args.no_eval_at_checkpoints,
            eval_score_threshold=args.eval_score_threshold,
        )
        run(data_cfg, model_cfg, train_cfg)
        return 0

    parser.error(f"unknown command {args.cmd!r}/{getattr(args, 'dataset', None)!r}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
