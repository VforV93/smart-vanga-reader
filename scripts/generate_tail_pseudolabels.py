"""Generate pseudo-tail labels by running stock Magi v2 across a prep corpus.

Neither Manga109-s nor MS92 annotates speech-bubble tails, so a
straight fine-tune of magi_v2_ultra would let the tail head collapse.
Solution: self-distillation — Magi v2 already predicts tails well
(``tail_detection_threshold=0.34`` by default), so we run it once
across the training pages and store its tail boxes as an overlay dir
the trainer can merge in alongside the real Manga109-s + MS92 labels.

Output layout mirrors the prep loaders::

    <out>/labels/<Book>__<NNN>.json

Each JSON is a partial :class:`svr.core.schema.Annotation`-shaped
payload containing only ``tail`` boxes; the trainer's dataset stage
unions these with the real labels on the same stem.

Meant to run on prefect-compute (GPU). ~8500 pages at batch_size=8
takes ~15-25 min on a modern GPU; on CPU it'd take hours and isn't
worth the wait.
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

import numpy as np
from PIL import Image
from tqdm import tqdm


def _load_magi_v2(device: str):
    """Minimal Magi v2 loader — same patches as svr.detect.magi_v2 uses."""
    import torch
    from transformers import AutoConfig, AutoModel

    from svr.detect.magi_v2 import _magiv2_load_patches

    if device == "auto":
        device = "cuda" if torch.cuda.is_available() else "cpu"

    cfg = AutoConfig.from_pretrained("ragavsachdeva/magiv2", trust_remote_code=True)
    cfg.detection_model_config.use_pretrained_backbone = False
    # Only OCR can be safely disabled: TrOCR is a separate encoder-decoder
    # so dropping it just leaves unexpected keys in the checkpoint (warning,
    # not error). ``disable_crop_embeddings`` on the other hand reshapes
    # the ``text_character_matching_head`` (dim 3*d_model+2*crop_hidden ->
    # 3*d_model), which fails to load the pretrained weights. Keep crop
    # embeddings on the model; we simply don't use them.
    cfg.disable_ocr = True

    with _magiv2_load_patches():
        model = AutoModel.from_pretrained(
            "ragavsachdeva/magiv2", trust_remote_code=True, config=cfg
        )
    model = model.to(device).eval()
    return model, device


def _pages_by_book(labels_dir: Path, images_dir: Path) -> dict[str, list[tuple[str, Path]]]:
    """Group prep JSONs by book stem prefix, sorted by page index within each book.

    Batching pages that share a book keeps the model's page ordering
    sensible for Magi's chapter-wide association code (which we
    otherwise don't use, but forming coherent batches keeps its
    bookkeeping happy).
    """
    out: dict[str, list[tuple[str, Path]]] = defaultdict(list)
    for jp in sorted(labels_dir.glob("*.json")):
        stem = jp.stem                     # e.g. "ARMS__003"
        book, _, page = stem.partition("__")
        payload = json.loads(jp.read_text())
        image_name = payload["image"]
        image_path = images_dir / image_name
        if not image_path.exists():
            continue
        out[book].append((stem, image_path))
    for book in out:
        out[book].sort(key=lambda t: t[0])
    return out


def _run_magi_on_batch(
    model, images_paths: list[Path]
) -> list[list[tuple[float, float, float, float]]]:
    """Return per-page list of tail xyxy boxes for a batch of page paths."""
    import torch

    images_rgb = [np.array(Image.open(p).convert("RGB")) for p in images_paths]
    with torch.no_grad():
        results = model.do_chapter_wide_prediction(
            images_rgb, {"images": [], "names": []}, use_tqdm=False, do_ocr=False
        )
    return [list(r.get("tails", [])) for r in results]


def _write_tail_overlay(
    stem: str, image_name: str, width: int, height: int,
    tails: list[tuple[float, float, float, float]], out_labels: Path,
) -> None:
    boxes = []
    for xyxy in tails:
        x1, y1, x2, y2 = (float(v) for v in xyxy)
        # Clamp to page + drop degenerate — Magi occasionally emits
        # boxes a pixel or two outside the image bounds.
        x1 = max(0.0, min(x1, float(width)))
        y1 = max(0.0, min(y1, float(height)))
        x2 = max(0.0, min(x2, float(width)))
        y2 = max(0.0, min(y2, float(height)))
        if x2 - x1 < 1 or y2 - y1 < 1:
            continue
        boxes.append({"cls": "tail", "xyxy": [x1, y1, x2, y2], "score": 1.0})
    payload = {
        "image": image_name,
        "width": width,
        "height": height,
        "flags": ["pseudo_labeled"],
        "boxes": boxes,
    }
    (out_labels / f"{stem}.json").write_text(json.dumps(payload, indent=2))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-root", type=Path, required=True,
                        help="Output dir of `svr-finetune prepare manga109s` "
                             "(contains labels/ + images/).")
    parser.add_argument("--out", type=Path, required=True,
                        help="Destination for tail overlay (writes labels/<stem>.json).")
    parser.add_argument("--device", default="auto", choices=["auto", "cuda", "cpu"])
    parser.add_argument("--batch-size", type=int, default=8,
                        help="Pages per Magi forward pass "
                             "(memory-bound; 8 fits comfortably on 24 GB).")
    parser.add_argument("--limit-per-book", type=int, default=None,
                        help="Sanity-check subset: cap pages per book.")
    parser.add_argument("--resume", action="store_true",
                        help="Skip pages whose overlay JSON already exists (safe restart).")
    args = parser.parse_args()

    labels_dir = args.data_root / "labels"
    images_dir = args.data_root / "images"
    if not labels_dir.is_dir() or not images_dir.is_dir():
        raise SystemExit(f"expected labels/ + images/ under {args.data_root}")

    out_labels = args.out / "labels"
    out_labels.mkdir(parents=True, exist_ok=True)

    print(f"[magi_v2] loading (device={args.device}) — this pulls TrOCR-less config")
    model, device = _load_magi_v2(args.device)
    print(f"[magi_v2] on {device}")

    pages_by_book = _pages_by_book(labels_dir, images_dir)
    total_pages = sum(len(v) for v in pages_by_book.values())
    print(f"[data] {len(pages_by_book)} books, {total_pages} pages")

    processed = 0
    written = 0
    pbar = tqdm(total=total_pages, desc="tail-pseudo", unit="page")
    for book, page_list in pages_by_book.items():
        if args.limit_per_book is not None:
            page_list = page_list[: args.limit_per_book]

        for start in range(0, len(page_list), args.batch_size):
            batch = page_list[start : start + args.batch_size]
            if args.resume:
                batch = [
                    (stem, p) for stem, p in batch if not (out_labels / f"{stem}.json").exists()
                ]
            if not batch:
                pbar.update(len(page_list[start : start + args.batch_size]))
                continue

            stems = [t[0] for t in batch]
            paths = [t[1] for t in batch]
            try:
                tails_per_page = _run_magi_on_batch(model, paths)
            except Exception as e:  # noqa: BLE001 — log and continue; one bad batch shouldn't kill an 8k-page run
                print(f"[warn] batch failed for {book} {stems[0]}..{stems[-1]}: {e}")
                pbar.update(len(batch))
                continue

            for stem, path, tails in zip(stems, paths, tails_per_page, strict=True):
                with Image.open(path) as im:
                    w, h = im.size
                _write_tail_overlay(stem, path.name, w, h, tails, out_labels)
                written += 1

            processed += len(batch)
            pbar.update(len(page_list[start : start + args.batch_size]))
    pbar.close()

    print(f"processed={processed} written={written} into {out_labels}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
