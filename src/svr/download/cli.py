"""svr-download: fetch manga chapters from supported sources."""

from __future__ import annotations

import argparse
from pathlib import Path

from svr.download import mangakatana, mangaplus, mha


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

    p_mp = sub.add_parser(
        "mangaplus", help="MangaPlus chapter (mangaplus.shueisha.co.jp)"
    )
    p_mp.add_argument(
        "--url", help="Viewer URL, https://mangaplus.shueisha.co.jp/viewer/{chapterId}"
    )
    p_mp.add_argument(
        "--chapter-id", type=int, help="Chapter id, as an alternative to --url"
    )
    p_mp.add_argument("--out", type=Path, required=True)
    p_mp.add_argument(
        "--delay", type=float, default=0.3, help="minimum seconds between request starts"
    )
    p_mp.add_argument(
        "--concurrency", type=int, default=6, help="page fetches in flight (1 = serial)"
    )
    p_mp.add_argument("--overwrite", action="store_true")
    p_mp.add_argument("--search", help="Print matching series and exit")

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

    if args.source == "mangaplus":
        if args.search:
            catalogue = mangaplus.TitleCatalogue(mangaplus.MangaPlusClient)
            for title in catalogue.search(args.search):
                print(f"{title.title_id:>8}  {title.name}  — {title.author}")
            return 0

        if not args.url and not args.chapter_id:
            p_mp.error("one of --url, --chapter-id or --search is required")
        url = args.url or mangaplus.viewer_url(args.chapter_id)

        def _log(done: int, total: int) -> None:
            print(f"  [{done}/{total}]", flush=True)

        meta = mangaplus.download_chapter(
            url, args.out, delay=args.delay, concurrency=args.concurrency,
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
