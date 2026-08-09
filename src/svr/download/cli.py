"""svr-download: fetch manga chapters from supported sources."""

from __future__ import annotations

import argparse
from pathlib import Path

from svr.download import mha


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Download manga chapter images.")
    sub = parser.add_subparsers(dest="source", required=True)

    p_mha = sub.add_parser("mha", help="My Hero Academia (themyheroacademia.com)")
    p_mha.add_argument("--chapter", type=int, required=True)
    p_mha.add_argument("--out", type=Path, required=True)
    p_mha.add_argument("--delay", type=float, default=0.3, help="seconds between requests")
    p_mha.add_argument("--overwrite", action="store_true")

    args = parser.parse_args(argv)

    if args.source == "mha":
        saved = mha.download_chapter(
            args.chapter, args.out, delay=args.delay, overwrite=args.overwrite
        )
        print(f"saved {len(saved)} pages to {args.out}")
        return 0

    parser.error(f"unknown source {args.source!r}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
