"""svr-reader: build a manifest and serve the web reader."""

from __future__ import annotations

import argparse
from pathlib import Path

from svr.reader.manifest import build_manifest, write_manifest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smart Vanga Reader tools.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_build = sub.add_parser("build", help="Build a reader manifest from predictions.")
    p_build.add_argument("--pred", type=Path, required=True, help="Predictions dir")
    p_build.add_argument("--pages", type=Path, required=True, help="Page images dir")
    p_build.add_argument("--out", type=Path, required=True, help="Manifest JSON output")
    p_build.add_argument(
        "--pages-base",
        default="pages",
        help="Relative URL path the reader will use to fetch pages (default: pages)",
    )
    p_build.add_argument("--chapter", default=None, help="Chapter label")

    args = parser.parse_args(argv)

    if args.command == "build":
        manifest = build_manifest(
            args.pred, args.pages, pages_base=args.pages_base, chapter=args.chapter
        )
        path = write_manifest(manifest, args.out)
        pages_ct = len(manifest["pages"])
        panels_ct = sum(len(p["panels"]) for p in manifest["pages"])
        print(f"wrote manifest -> {path} ({pages_ct} pages, {panels_ct} panels)")
        return 0

    parser.error(f"unknown command {args.command!r}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
