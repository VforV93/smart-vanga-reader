"""Pseudo-label a directory tree of manga pages with magi_v3 (SVR adapter).

Meant to feed into a future magi_v2_ultra fine-tune: bigger teacher
(magiv3 ~ 800M) labels a corpus of Western / modern / non-Manga109
titles, then magi_v2_ultra distils that signal into a CPU-friendly
detector.

Input layout expected (produced by ``scripts/download_western_corpus.py``)::

    <src>/{series_slug}/chapter-{N}/{001..NNN}.{jpg|webp}

Output layout mirrors the prep scripts under :mod:`svr.finetune.prepare` —
flat ``labels/`` + ``images/`` (images are symlinks back to the source)
keyed on ``<series>__<chapter>__<page>.{json,jpg}`` so the trainer's
``load_samples`` can consume it via ``--data-root`` unchanged::

    <out>/
      labels/berserk__chapter-1__001.json
      images/berserk__chapter-1__001.jpg  (symlink)

Idempotent: pages whose label JSON already exists are skipped, so
long runs can be interrupted and resumed cheaply. All emitted boxes
carry ``score=1.0`` (magi_v3 doesn't expose per-box confidence — it's
a text-generation model).
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path

from PIL import Image
from tqdm import tqdm

from svr.detect.magi_v3 import MagiV3Predictor


_IMAGE_EXTS: tuple[str, ...] = (".webp", ".jpg", ".jpeg", ".png")


def _iter_pages(src: Path) -> list[tuple[str, Path]]:
    """Yield (stem, image_path) for every page under ``src``.

    Stem is the flat filename we use in ``<out>/{labels,images}/`` so
    trainer's flat loader doesn't collide. Series slug and chapter are
    inferred from the directory hierarchy.
    """
    out: list[tuple[str, Path]] = []
    for series_dir in sorted(p for p in src.iterdir() if p.is_dir()):
        for chapter_dir in sorted(p for p in series_dir.iterdir() if p.is_dir()):
            for img in sorted(chapter_dir.iterdir()):
                if img.suffix.lower() not in _IMAGE_EXTS:
                    continue
                stem = f"{series_dir.name}__{chapter_dir.name}__{img.stem}"
                out.append((stem, img))
    return out


def _write_pseudo(
    stem: str,
    image_path: Path,
    out_labels: Path,
    out_images: Path,
    boxes: list,
    width: int,
    height: int,
) -> None:
    """Write one page's label JSON + create the flat image symlink.

    Symlink not copy: pseudo-training corpora can hit hundreds of GB
    of manga scans, and doubling that with copies is a needless waste
    of the training host's SSD.
    """
    image_name = f"{stem}{image_path.suffix.lower()}"
    payload = {
        "image": image_name,
        "width": width,
        "height": height,
        "flags": ["pseudo_labeled"],
        "boxes": [
            {"cls": b.cls, "xyxy": list(b.xyxy), "score": float(b.score)}
            for b in boxes
        ],
    }
    (out_labels / f"{stem}.json").write_text(json.dumps(payload, indent=2))

    link = out_images / image_name
    if not link.exists() and not link.is_symlink():
        # Absolute target so the ``out`` root can be moved without
        # breaking references, matching the manga109s prep script's rule.
        link.symlink_to(image_path.resolve())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--src", type=Path, required=True,
                        help="Directory of downloaded chapters "
                             "(<src>/{series}/chapter-{N}/*.jpg).")
    parser.add_argument("--out", type=Path, required=True,
                        help="Output root — writes labels/ + images/ underneath.")
    parser.add_argument(
        "--adapter", type=Path,
        default=Path("models/finetune/magiv3-svr-v2/final/language_model"),
        help="SVR magi_v3 LoRA adapter dir. Set to '' or 'none' to use stock magi_v3 "
             "(only emits panel/text/character/tail — no balloon/face/sfx).",
    )
    parser.add_argument("--device", default="cuda", choices=["auto", "cuda", "mps", "cpu"])
    parser.add_argument("--dtype", default="auto", choices=["auto", "fp16", "bf16", "fp32"])
    parser.add_argument("--num-beams", type=int, default=3,
                        help="Beam width for magi_v3 decoding (production default 3).")
    parser.add_argument("--resume", action="store_true",
                        help="Skip pages whose label JSON already exists (safe restart).")
    parser.add_argument("--limit", type=int, default=None,
                        help="Cap pages processed (smoke tests).")
    args = parser.parse_args()

    if not args.src.is_dir():
        raise SystemExit(f"src not found: {args.src}")
    out_labels = args.out / "labels"
    out_images = args.out / "images"
    out_labels.mkdir(parents=True, exist_ok=True)
    out_images.mkdir(parents=True, exist_ok=True)

    pages = _iter_pages(args.src)
    if args.limit is not None:
        pages = pages[: args.limit]
    if not pages:
        raise SystemExit(f"no images found under {args.src}")

    print(f"[data] {len(pages)} candidate pages under {args.src}")

    adapter_dir = None if str(args.adapter).lower() in ("", "none") else args.adapter
    predictor = MagiV3Predictor(
        adapter_dir=adapter_dir,
        device=args.device,
        dtype=args.dtype,
        num_beams=args.num_beams,
    )
    print(f"[model] loading magi_v3 (adapter={adapter_dir})")
    predictor._ensure_loaded()
    print(f"[model] ready on {predictor._device}")

    cls_counter: Counter[str] = Counter()
    processed = 0
    skipped = 0
    written = 0

    for stem, image_path in tqdm(pages, desc="magi_v3", unit="page"):
        if args.resume and (out_labels / f"{stem}.json").exists():
            skipped += 1
            continue
        try:
            # Predict one page at a time — magi_v3 is autoregressive, so
            # batching wouldn't help the throughput much and hurts memory.
            ann = predictor.predict_pages([image_path])[0]
        except Exception as e:  # noqa: BLE001 — corrupt PNG etc. shouldn't kill the run
            print(f"[warn] {stem}: {e.__class__.__name__}: {e}")
            continue

        with Image.open(image_path) as im:
            w, h = im.size
        _write_pseudo(stem, image_path, out_labels, out_images, ann.boxes, w, h)
        for b in ann.boxes:
            cls_counter[b.cls] += 1
        processed += 1
        written += 1

    print(f"\nprocessed={processed} written={written} skipped(resume)={skipped}")
    print(f"class counts across pseudo-labels: {dict(cls_counter)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
