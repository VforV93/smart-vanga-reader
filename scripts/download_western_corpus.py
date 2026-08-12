"""Batch-download Western/modern manga chapters into a pseudo-label corpus.

Reads a config file (see :file:`pseudo_western_config.json`) mapping
``series_slug -> {url, chapters[]}`` and drives :func:`svr.download.mangakatana.download_chapter`
one chapter at a time. Layout on disk::

    <out>/{series_slug}/chapter-{N}/{001..NNN}.{jpg|webp}

Idempotent: a chapter directory is skipped if it already contains any
image files (see ``--overwrite`` to force). Wraps each download in a
try/except so one 404 or 429 doesn't kill the whole run.

Meant to be run on the same host that will host pseudo-labeling next —
saves the "rsync corpus over the tunnel" round-trip.
"""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path

from svr.download.mangakatana import download_chapter


_IMAGE_EXTS: tuple[str, ...] = (".webp", ".jpg", ".jpeg", ".png")


def _has_images(chapter_dir: Path) -> bool:
    if not chapter_dir.is_dir():
        return False
    for ext in _IMAGE_EXTS:
        if any(chapter_dir.glob(f"*{ext}")):
            return True
    return False


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, required=True,
                        help="JSON config mapping series_slug -> {url, chapters[]}.")
    parser.add_argument("--out", type=Path, required=True,
                        help="Destination root — writes <out>/{slug}/chapter-{N}/.")
    parser.add_argument("--delay", type=float, default=0.5,
                        help="Seconds between page requests (be nice to the CDN).")
    parser.add_argument("--overwrite", action="store_true",
                        help="Re-download chapters that already have images.")
    parser.add_argument("--only-series", nargs="+", default=None,
                        help="Restrict to these series slugs (default: all in config).")
    args = parser.parse_args()

    cfg = json.loads(args.config.read_text())
    series_map: dict[str, dict] = cfg.get("series", {})
    if args.only_series:
        wanted = set(args.only_series)
        series_map = {k: v for k, v in series_map.items() if k in wanted}
    if not series_map:
        raise SystemExit("no series to download — check --config / --only-series")

    total_ok = 0
    total_fail = 0
    for slug, entry in series_map.items():
        base_url = entry["url"].rstrip("/")
        chapters = [str(c) for c in entry["chapters"]]
        print(f"\n== {slug} ({len(chapters)} chapter(s)) ==")
        for chap in chapters:
            chap_dir = args.out / slug / f"chapter-{chap}"
            if _has_images(chap_dir) and not args.overwrite:
                print(f"  skip  chapter-{chap} (already has images)")
                total_ok += 1
                continue
            chap_url = f"{base_url}/c{chap}"
            try:
                # svr.download.mangakatana already handles the paced fetch +
                # CDN failover; nothing extra to layer here.
                meta = download_chapter(
                    chap_url, chap_dir, delay=args.delay, overwrite=args.overwrite
                )
                print(f"  ok    chapter-{chap} — {meta.page_count} pages ({meta.title or 'no title'})")
                total_ok += 1
            except Exception as e:  # noqa: BLE001 — one bad chapter shouldn't kill the batch
                print(f"  FAIL  chapter-{chap} — {e.__class__.__name__}: {e}")
                total_fail += 1
            time.sleep(args.delay)

    print(f"\nsummary: ok={total_ok} fail={total_fail}")
    return 0 if total_fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
