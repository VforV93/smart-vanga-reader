"""Probe whether MangaKatana is reachable from *this* host.

The connector (``svr.download.mangakatana``) gets past Cloudflare by
impersonating Chrome's TLS fingerprint via ``curl_cffi``. That handles
one of Cloudflare's inputs; the other is **IP reputation**, and that is
the one that changes when the worker moves from a laptop on a
residential ISP to a datacenter.

So this script answers a deployment question, not a code question: does
the same connector, unchanged, still work from here? Run it wherever the
worker might live — a CI runner, a droplet, an App Platform console.

    .venv/bin/python scripts/probe_source.py [chapter-url]

Exit status is the verdict: 0 reachable, 1 blocked or degraded. The full
report goes to stdout either way — a block is information, not a crash,
so nothing here raises on a bad answer.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

DEFAULT_URL = "https://mangakatana.com/manga/boku-no-hero-academia.551/c1"

# Substrings that only appear in a Cloudflare interstitial, never in a
# served chapter page. Deliberately excludes the bare word "cloudflare":
# MangaKatana sits behind Cloudflare even when it serves us normally, so
# matching that would report a block on every successful fetch.
CHALLENGE_MARKERS = (
    "just a moment",
    "__cf_chl",
    "cf-challenge",
    "attention required",
    "enable javascript and cookies",
    "checking your browser",
)


def _rule(title: str) -> None:
    print(f"\n{'─' * 4} {title} {'─' * max(4, 60 - len(title))}")


def report_host() -> None:
    """Record which network we are speaking from — the whole variable."""
    _rule("host")
    try:
        from curl_cffi import requests as cffi

        info = cffi.get("https://ipinfo.io/json", timeout=10).json()
        print(f"  ip       {info.get('ip')}")
        print(f"  org      {info.get('org')}")
        print(f"  region   {info.get('region')}, {info.get('country')}")
    except Exception as e:  # best-effort context, never fatal
        print(f"  (could not determine: {e})")


def _describe(resp, elapsed: float, body: str) -> list[str]:
    """Print the shared response detail; return any challenge markers."""
    hits = [m for m in CHALLENGE_MARKERS if m in body.lower()]
    print(f"  status        {resp.status_code} in {elapsed:.2f}s")
    print(f"  content-type  {resp.headers.get('content-type')}")
    print(f"  server        {resp.headers.get('server')}")
    # Set by Cloudflare when it actually intervened, which is what
    # distinguishes "behind Cloudflare" from "blocked by Cloudflare".
    if resp.headers.get("cf-mitigated"):
        print(f"  cf-mitigated  {resp.headers['cf-mitigated']}  <-- intervened")
    print(f"  challenge     {hits or 'no markers'}")
    return hits


def probe_chapter_page(url: str) -> tuple[bool, str]:
    """Fetch the chapter HTML the way the connector does.

    Returns ``(served, html)`` — the HTML feeds the CDN probe below.
    """
    _rule("chapter page (mangakatana.com)")
    from curl_cffi import requests as cffi

    from svr.download.mangakatana import BROWSER_IMPERSONATE

    session = cffi.Session(impersonate=BROWSER_IMPERSONATE)
    started = time.monotonic()
    try:
        resp = session.get(url, timeout=30)
    except Exception as e:
        print(f"  TRANSPORT ERROR  {type(e).__name__}: {e}")
        return False, ""
    elapsed = time.monotonic() - started

    body = resp.text or ""
    hits = _describe(resp, elapsed, body)
    print(f"  body          {len(body)} bytes")

    if resp.status_code != 200:
        print(f"  => BLOCKED (HTTP {resp.status_code})")
        return False, body
    if hits:
        # The dangerous case: 200 OK carrying an interstitial. The real
        # connector would parse this as a chapter page, find no images,
        # and surface "chapter not found" — a misleading error.
        print("  => BLOCKED (200 OK, but the body is a challenge page)")
        return False, body
    print("  => served")
    return True, body


def probe_cdn_image(html: str, referer: str) -> bool:
    """Fetch one page image from the CDN.

    This is the host that matters. Per the connector's own docstring it
    is ``i1.mangakatana.com`` that is "fronted by Cloudflare and
    TLS-fingerprints clients" — the HTML host is comparatively open. A
    probe that only fetched the chapter page would report REACHABLE
    while the images, which are the actual payload, were blocked.
    """
    _rule("CDN image (the Cloudflare-fronted host)")
    from curl_cffi import requests as cffi

    from svr.download.mangakatana import BROWSER_IMPERSONATE, extract_page_urls

    urls = extract_page_urls(html)
    if not urls:
        print("  could not extract page URLs from the HTML")
        return False
    target = urls[0]
    print(f"  host          {target.split('/')[2]}")

    # Referer is pinned to the chapter URL exactly as the connector does;
    # the CDN rejects hotlinking without it.
    session = cffi.Session(impersonate=BROWSER_IMPERSONATE)
    session.headers.update({"Referer": referer})
    started = time.monotonic()
    try:
        resp = session.get(target, timeout=60)
    except Exception as e:
        print(f"  TRANSPORT ERROR  {type(e).__name__}: {e}")
        return False
    elapsed = time.monotonic() - started

    content = resp.content or b""
    # Judge by magic bytes, not content-type: this CDN serves real images
    # as application/octet-stream, and the connector itself falls back to
    # the URL extension because of it. Sniffing is what actually
    # distinguishes an image from a challenge page.
    kind = _image_kind(content)
    body = "" if kind else (resp.text or "")
    hits = _describe(resp, elapsed, body)
    print(f"  bytes         {len(content)}")
    print(f"  sniffed       {kind or 'not an image'}")

    if resp.status_code != 200:
        print(f"  => BLOCKED (HTTP {resp.status_code})")
        return False
    if hits or kind is None:
        print("  => BLOCKED (200 OK but the payload is not image data)")
        return False
    print("  => served")
    return True


def _image_kind(data: bytes) -> str | None:
    """Identify image bytes by signature. ``None`` if it isn't one."""
    if data.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "webp"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "gif"
    return None


def probe_full_download(url: str) -> bool:
    """Run the real connector end to end.

    This is the part a single request cannot answer: a chapter is 50+
    sequential fetches to one host, which is exactly the shape that trips
    rate limiting. Passing one request and failing at page 30 is a
    plausible outcome, and it is the one that would only show up in
    production.
    """
    _rule("full chapter download (the real connector)")
    from svr.download import mangakatana as mk

    with TemporaryDirectory() as tmp:
        started = time.monotonic()
        try:
            meta = mk.download_chapter(url, Path(tmp) / "pages")
        except mk.MangaKatanaError as e:
            print(f"  {type(e).__name__}: {e}")
            print("  => FAILED")
            return False
        except Exception as e:
            print(f"  unexpected {type(e).__name__}: {e}")
            print("  => FAILED")
            return False
        elapsed = time.monotonic() - started
        saved = len(list((Path(tmp) / "pages").glob("*.jpg"))) + len(
            list((Path(tmp) / "pages").glob("*.webp"))
        )

    print(f"  series        {meta.series}")
    print(f"  chapter       {meta.chapter} — {meta.title}")
    print(f"  pages         {meta.page_count} declared, {saved} saved")
    print(f"  elapsed       {elapsed:.1f}s")
    if saved < meta.page_count:
        print("  => DEGRADED (some pages did not download)")
        return False
    print("  => complete")
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", nargs="?", default=DEFAULT_URL)
    parser.add_argument(
        "--page-only",
        action="store_true",
        help="Skip the full download; fetch only the chapter page.",
    )
    args = parser.parse_args()

    print(f"probing {args.url}")
    report_host()

    page_ok, html = probe_chapter_page(args.url)
    cdn_ok = probe_cdn_image(html, args.url) if page_ok else None
    download_ok = None
    if cdn_ok and not args.page_only:
        download_ok = probe_full_download(args.url)

    def _state(v: object, yes: str, no: str) -> str:
        return yes if v else ("not attempted" if v is None else no)

    _rule("verdict")
    print(
        json.dumps(
            {
                "url": args.url,
                "chapter_page": _state(page_ok, "served", "blocked"),
                "cdn_image": _state(cdn_ok, "served", "blocked"),
                "full_download": _state(download_ok, "complete", "failed"),
            },
            indent=2,
        )
    )

    if not page_ok:
        print("\nVERDICT: BLOCKED at the chapter page — URL ingestion cannot work here.")
        return 1
    if not cdn_ok:
        print(
            "\nVERDICT: BLOCKED at the CDN — the page parses but no images can be "
            "fetched, so chapters would fail mid-download."
        )
        return 1
    if download_ok is False:
        print("\nVERDICT: DEGRADED — single requests pass, a full chapter does not.")
        return 1
    print("\nVERDICT: REACHABLE — the connector works unchanged from this host.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
