"""svr-reader: build a manifest and serve the web reader."""

from __future__ import annotations

import argparse
import http.server
import os
import shutil
import socketserver
import webbrowser
from pathlib import Path

from svr.core.paths import REPO_ROOT
from svr.reader.manifest import build_manifest, pages_from_dir, write_manifest

# Static assets served by the ``serve`` subcommand. Overridable via
# ``SVR_READER_WEB_DIR`` so a future package split (or a dev copy of the
# reader hosted elsewhere) doesn't have to touch this file.
_WEB_DIR = Path(
    os.environ.get("SVR_READER_WEB_DIR", REPO_ROOT / "apps" / "web" / "public" / "reader")
)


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

    p_serve = sub.add_parser(
        "serve",
        help="Serve the web reader (static files + manifest + pages) over HTTP.",
    )
    p_serve.add_argument(
        "--manifest", type=Path, required=True, help="Manifest JSON file"
    )
    p_serve.add_argument(
        "--pages", type=Path, required=True, help="Page images directory"
    )
    p_serve.add_argument("--port", type=int, default=8000)
    p_serve.add_argument(
        "--no-open", action="store_true", help="Don't auto-open a browser tab."
    )
    p_serve.add_argument(
        "--debug-boxes", action="store_true",
        help="Open the reader with the debug overlay on (colour-coded raw detections).",
    )

    args = parser.parse_args(argv)

    if args.command == "build":
        manifest = build_manifest(
            args.pred,
            pages_from_dir(args.pages),
            pages_base=args.pages_base,
            chapter=args.chapter or args.pages.name,
        )
        path = write_manifest(manifest, args.out)
        pages_ct = len(manifest["pages"])
        panels_ct = sum(len(p["panels"]) for p in manifest["pages"])
        skip_ct = sum(1 for p in manifest["pages"] if p.get("skip"))
        print(
            f"wrote manifest -> {path} "
            f"({pages_ct} pages, {panels_ct} panels, {skip_ct} skip)"
        )
        return 0

    if args.command == "serve":
        return _serve(
            args.manifest,
            args.pages,
            args.port,
            open_browser=not args.no_open,
            debug_boxes=args.debug_boxes,
        )

    parser.error(f"unknown command {args.command!r}")
    return 2


def _serve(
    manifest_path: Path,
    pages_dir: Path,
    port: int,
    *,
    open_browser: bool,
    debug_boxes: bool = False,
) -> int:
    """Stage web/ + manifest + pages into a temp dir under the same origin and serve it."""
    import tempfile

    if not manifest_path.exists():
        raise SystemExit(f"manifest not found: {manifest_path}")
    if not pages_dir.exists():
        raise SystemExit(f"pages dir not found: {pages_dir}")
    if not _WEB_DIR.exists():
        raise SystemExit(f"web/ not found at {_WEB_DIR}")

    root = Path(tempfile.mkdtemp(prefix="svr-reader-"))
    for f in _WEB_DIR.iterdir():
        if f.is_file():
            shutil.copy2(f, root / f.name)
    shutil.copy2(manifest_path, root / "manifest.json")
    # Symlink pages dir so we don't copy 10 MB of images.
    (root / "pages").symlink_to(pages_dir.resolve())

    class Handler(http.server.SimpleHTTPRequestHandler):
        def __init__(self, *a, **k):
            super().__init__(*a, directory=str(root), **k)

        def log_message(self, format, *args):  # keep the terminal quiet
            pass

    url = f"http://localhost:{port}/reader.html"
    if debug_boxes:
        url += "?debug=1"
    with socketserver.TCPServer(("", port), Handler) as httpd:
        print(f"serving {root} at {url}")
        print("press Ctrl+C to stop")
        if open_browser:
            webbrowser.open(url)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\nstopped")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
