"""svr-download: fetch manga chapters from supported sources."""

from __future__ import annotations

import argparse
from pathlib import Path

from svr.download import mangakatana, mha


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Download manga chapter images.")
    sub = parser.add_subparsers(dest="source", required=True)

    p_mha = sub.add_parser("mha", help="My Hero Academia (themyheroacademia.com)")
    p_mha.add_argument("--chapter", type=int, required=True)
    p_mha.add_argument("--out", type=Path, required=True)
    p_mha.add_argument("--delay", type=float, default=0.3, help="seconds between requests")
    p_mha.add_argument("--overwrite", action="store_true")

    p_mk = sub.add_parser("mangakatana", help="MangaKatana chapter (mangakatana.com)")
    p_mk.add_argument("--url", required=True, help="Full chapter URL")
    p_mk.add_argument("--out", type=Path, required=True)
    p_mk.add_argument(
        "--delay", type=float, default=0.3, help="minimum seconds between request starts"
    )
    p_mk.add_argument(
        "--concurrency", type=int, default=6, help="page fetches in flight (1 = serial)"
    )
    p_mk.add_argument("--overwrite", action="store_true")

    args = parser.parse_args(argv)

    if args.source == "mha":
        saved = mha.download_chapter(
            args.chapter, args.out, delay=args.delay, overwrite=args.overwrite
        )
        print(f"saved {len(saved)} pages to {args.out}")
        return 0

    if args.source == "mangakatana":
        def _log(done: int, total: int) -> None:
            print(f"  [{done}/{total}]", flush=True)

        meta = mangakatana.download_chapter(
            args.url, args.out, delay=args.delay, concurrency=args.concurrency,
            overwrite=args.overwrite, on_progress=_log,
        )
        title_bit = f" — {meta.title}" if meta.title else ""
        print(
            f"saved {meta.page_count} pages of {meta.series} "
            f"chapter {meta.chapter}{title_bit} to {args.out}"
        )
        return 0

    parser.error(f"unknown source {args.source!r}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
