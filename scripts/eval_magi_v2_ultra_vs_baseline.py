"""Comparative eval: stock Magi v2 baseline vs magi_v2_ultra checkpoints.

Two held-out sets are scored end-to-end for each predictor:

* **Manga109-s val slice** — reproduces the trainer's 2% val split
  (``val_fraction=0.02, seed=0`` on the Manga109-s + MS92 sample list,
  no tail-overlay so we don't leak self-generated pseudo-labels back
  into the GT). ~164 pages.
* **MHA chapter 1** — 10 self-labelled pages in the same LabelMe format
  the trainer already used for in-training det-eval.

For each predictor we report the two super-class views the codebase
already uses (``text_any`` and ``balloon_any``) plus the raw ``panel``
/ ``character`` APs. ``face`` is a magi_v2_ultra-only class (baseline
Magi v2 has no face head), reported when the GT set carries it.
``tail`` is never scored — the only tail supervision we have is
self-distilled from Magi v2, so evaluating either model on it would be
circular.
"""

from __future__ import annotations

import argparse
import gc
import json
from dataclasses import replace
from pathlib import Path

from PIL import Image

from svr.core.schema import Annotation, Box, load_dir
from svr.eval.collapse import collapse_balloon_like, collapse_text_like
from svr.eval.metrics import evaluate
from svr.finetune.train.magiv2_dataset import (
    MagiV2UltraDataConfig,
    load_samples,
    train_val_split,
)


# ── Loading ────────────────────────────────────────────────────────────────


def _annotation_from_prep(sample: dict) -> tuple[str, Annotation]:
    """Turn a load_samples() dict into an ``(image_name, Annotation)`` pair.

    load_samples yields ``{"image_path", "width", "height", "boxes"}`` where
    each box is a dict on disk. We rehydrate to :class:`Box` objects so the
    same evaluator that scores :class:`Annotation` GT can consume them.
    """
    p: Path = sample["image_path"]
    boxes = [
        Box(cls=b["cls"], xyxy=tuple(b["xyxy"]), score=float(b.get("score", 1.0)))
        for b in sample["boxes"]
    ]
    return p.name, Annotation(
        image=p.name, width=sample["width"], height=sample["height"], boxes=boxes
    )


def load_manga109_val(
    data_root: Path,
    ms92_root: Path,
    val_fraction: float,
    seed: int,
) -> tuple[dict[str, Annotation], list[Path]]:
    """Reproduce the trainer's val split. No tail overlay — see module doc."""
    cfg = MagiV2UltraDataConfig(
        data_root=data_root,
        ms92_root=ms92_root,
        tail_overlay_root=None,
        limit=None,
        seed=seed,
    )
    samples = load_samples(cfg)
    _train, val = train_val_split(samples, val_fraction, seed)
    gt: dict[str, Annotation] = {}
    paths: list[Path] = []
    for s in val:
        name, ann = _annotation_from_prep(s)
        gt[name] = ann
        paths.append(s["image_path"])
    return gt, paths


def load_mha_gt(mha_gt_dir: Path, mha_pages_dir: Path) -> tuple[dict[str, Annotation], list[Path]]:
    gt = load_dir(mha_gt_dir, kind="labelme")
    paths: list[Path] = []
    for image_name in gt:
        stem = Path(image_name).stem
        for ext in (".webp", ".jpg", ".jpeg", ".png"):
            cand = mha_pages_dir / f"{stem}{ext}"
            if cand.exists():
                paths.append(cand)
                break
    return gt, paths


# ── Prediction ─────────────────────────────────────────────────────────────


def _run_batched(predictor, paths: list[Path], batch_size: int) -> list[Annotation]:
    """Predict in batches so we don't hold hundreds of pages of activations
    in one shot. ``predict_pages`` accepts any iterable of Paths — chunking
    keeps peak GPU memory bounded regardless of eval-set size.
    """
    out: list[Annotation] = []
    for i in range(0, len(paths), batch_size):
        out.extend(predictor.predict_pages(paths[i : i + batch_size]))
    return out


def make_baseline(device: str):
    from svr.detect.magi_v2 import MagiV2Predictor

    return MagiV2Predictor(device=device)


def make_ultra(weights_dir: Path, device: str, score_threshold: float):
    from svr.detect.magi_v2_ultra import MagiV2UltraPredictor

    return MagiV2UltraPredictor(
        weights_dir=weights_dir, device=device, score_threshold=score_threshold
    )


# ── Scoring ────────────────────────────────────────────────────────────────


def _view_report(
    gt: dict[str, Annotation],
    preds: dict[str, Annotation],
    collapse_fn,
    classes: tuple[str, ...],
) -> dict:
    """Apply a collapse to both sides, then evaluate on the given classes."""
    gt_v = {k: collapse_fn(v) for k, v in gt.items()}
    preds_v = {k: collapse_fn(v) for k, v in preds.items()}
    report = evaluate(gt_v, preds_v, classes=classes)
    return {
        "mAP": report.map,
        "per_class": {c: report.per_class[c] for c in classes},
    }


def _identity(ann: Annotation) -> Annotation:
    return ann


def score_predictor(
    gt: dict[str, Annotation], preds: dict[str, Annotation]
) -> dict:
    """Compute the same three views the in-training eval uses, plus face.

    Returns a nested dict::

        {
          "text_any":    {"mAP": ..., "per_class": {panel/text/character: ClassMetrics}},
          "balloon_any": {"mAP": ..., "per_class": {panel/balloon/character: ClassMetrics}},
          "face":        ClassMetrics | None,
        }

    ``face`` is only meaningful when the GT set actually labels it (Manga109).
    Baseline Magi v2 has no face head, so ``face.n_gt > 0, face.tp == 0`` for
    it — that reads as "baseline can't detect faces", which is the correct
    conclusion.
    """
    out = {
        "text_any": _view_report(
            gt, preds, collapse_text_like, ("panel", "text", "character")
        ),
        "balloon_any": _view_report(
            gt, preds, collapse_balloon_like, ("panel", "balloon", "character")
        ),
    }
    # face — evaluate only if GT contains any face box.
    has_face_gt = any(b.cls == "face" for a in gt.values() for b in a.boxes)
    if has_face_gt:
        face_report = evaluate(gt, preds, classes=("face",))
        out["face"] = face_report.per_class["face"]
    else:
        out["face"] = None
    return out


# ── Reporting ──────────────────────────────────────────────────────────────


def _fmt(v: float | None, width: int = 6) -> str:
    return "  n/a " if v is None else f"{v:>{width}.3f}"


def print_table(set_name: str, n_pages: int, results: list[tuple[str, dict]]) -> None:
    print()
    print(f"=== {set_name}  (n={n_pages}) ===")
    header = (
        f"{'model':<20s} | {'text_any':>8s} | {'balloon_any':>11s} | "
        f"{'panel_AP':>8s} | {'char_AP':>7s} | {'text_AP':>7s} | "
        f"{'ball_AP':>7s} | {'face_AP':>7s}"
    )
    print(header)
    print("-" * len(header))
    for name, r in results:
        text_ap = r["text_any"]["per_class"]["text"].ap
        ball_ap = r["balloon_any"]["per_class"]["balloon"].ap
        panel_ap = r["text_any"]["per_class"]["panel"].ap
        char_ap = r["text_any"]["per_class"]["character"].ap
        face_ap = r["face"].ap if r["face"] is not None else None
        print(
            f"{name:<20s} | {r['text_any']['mAP']:>8.3f} | "
            f"{r['balloon_any']['mAP']:>11.3f} | "
            f"{panel_ap:>8.3f} | {char_ap:>7.3f} | "
            f"{text_ap:>7.3f} | {ball_ap:>7.3f} | {_fmt(face_ap, 7)}"
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, default=Path("data/finetune/manga109s"))
    parser.add_argument("--ms92-root", type=Path, default=Path("data/finetune/ms92"))
    parser.add_argument("--mha-gt-dir", type=Path, default=Path("data/labels/mha/chapter-1"))
    parser.add_argument("--mha-pages-dir", type=Path, default=Path("data/raw/mha/chapter-1"))
    parser.add_argument("--checkpoints-root", type=Path, default=Path("models/finetune/magi-v2-ultra-v1"))
    parser.add_argument(
        "--checkpoints", nargs="+", default=["step-2000", "step-4000", "step-6000", "step-8000", "step-10000", "final"],
    )
    parser.add_argument(
        "--checkpoint-path", action="append", default=[],
        help="Explicit '<label>:<absolute-or-relative-path>' pair. Repeatable. "
             "When one or more are provided, --checkpoints-root/--checkpoints "
             "are ignored and only these paths are evaluated. Use to compare "
             "checkpoints across training runs in one table.",
    )
    parser.add_argument("--val-fraction", type=float, default=0.02)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--device", default="cuda")
    parser.add_argument("--batch-size", type=int, default=8)
    parser.add_argument("--score-threshold", type=float, default=0.3)
    parser.add_argument("--include-baseline", action="store_true", default=True)
    parser.add_argument("--no-baseline", dest="include_baseline", action="store_false")
    parser.add_argument("--limit-val", type=int, default=None,
                        help="Subsample the Manga109 val set (smoke tests).")
    args = parser.parse_args()

    print("[data] loading Manga109-s val slice")
    manga_gt, manga_paths = load_manga109_val(
        args.data_root, args.ms92_root, args.val_fraction, args.seed
    )
    if args.limit_val is not None:
        manga_paths = manga_paths[: args.limit_val]
        wanted_names = {p.name for p in manga_paths}
        manga_gt = {k: v for k, v in manga_gt.items() if k in wanted_names}
    print(f"[data] manga109 val pages: {len(manga_paths)}")

    print("[data] loading MHA chapter-1")
    mha_gt, mha_paths = load_mha_gt(args.mha_gt_dir, args.mha_pages_dir)
    print(f"[data] mha pages: {len(mha_paths)}")

    predictor_specs: list[tuple[str, callable]] = []
    if args.include_baseline:
        predictor_specs.append(("magi_v2 (baseline)", lambda: make_baseline(args.device)))

    # Explicit --checkpoint-path pairs take precedence over the
    # --checkpoints-root sweep — that's how we compare across training runs.
    if args.checkpoint_path:
        for spec in args.checkpoint_path:
            if ":" not in spec:
                raise SystemExit(f"--checkpoint-path expects '<label>:<path>', got {spec!r}")
            label, _, raw_path = spec.partition(":")
            weights = Path(raw_path)
            if not weights.is_dir():
                print(f"[skip] {label}: no checkpoint at {weights}")
                continue
            predictor_specs.append(
                (label, lambda w=weights: make_ultra(w, args.device, args.score_threshold))
            )
    else:
        for name in args.checkpoints:
            weights = args.checkpoints_root / name
            if not weights.is_dir():
                print(f"[skip] {name}: no checkpoint at {weights}")
                continue
            # Default-argument trick so each lambda captures its own name/weights.
            predictor_specs.append(
                (name, lambda w=weights: make_ultra(w, args.device, args.score_threshold))
            )

    manga_results: list[tuple[str, dict]] = []
    mha_results: list[tuple[str, dict]] = []

    for name, factory in predictor_specs:
        print()
        print(f"[predict] {name}")
        predictor = factory()
        predictor._ensure_loaded()
        print(f"  manga109 val: {len(manga_paths)} pages")
        manga_preds_list = _run_batched(predictor, manga_paths, args.batch_size)
        print(f"  mha: {len(mha_paths)} pages")
        mha_preds_list = _run_batched(predictor, mha_paths, args.batch_size)

        # Predictions come back with Annotation.image = filename (from Path.name),
        # matching the GT dict keys.
        manga_preds = {a.image: a for a in manga_preds_list}
        mha_preds = {a.image: a for a in mha_preds_list}

        manga_results.append((name, score_predictor(manga_gt, manga_preds)))
        mha_results.append((name, score_predictor(mha_gt, mha_preds)))

        # Free VRAM before loading the next checkpoint.
        del predictor
        gc.collect()
        try:
            import torch

            torch.cuda.empty_cache()
        except Exception:
            pass

    print_table("Manga109-s val (with MS92 balloon overlays)", len(manga_paths), manga_results)
    print_table("MHA chapter-1 (LabelMe GT)", len(mha_paths), mha_results)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
