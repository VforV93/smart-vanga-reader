"""Downloader for My Hero Academia chapters on themyheroacademia.com.

The chapter reader page renders every page as a plain ``<img src="...">``, so
scraping is straightforward: fetch the HTML, keep img elements whose src points
at the CDN, and download each in order.

The CDN (Cloudflare in front of ``cache.imagemanga.online``) rejects plain
``requests`` calls: it TLS-fingerprints the client and returns 403 to anything
that doesn't look like a real browser. We use ``curl_cffi`` to impersonate a
Chrome TLS handshake, and pin ``Referer`` to the exact chapter URL (setting it
to the series root also 403s).
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from bs4 import BeautifulSoup
from curl_cffi import requests as cffi_requests
from tqdm import tqdm

BASE_URL = "https://themyheroacademia.com/manga/my-hero-academia-3"
CDN_HOST = "cache.imagemanga.online"
BROWSER_IMPERSONATE = "chrome"


@dataclass(frozen=True)
class PageRef:
    index: int  # 1-based page number as it appears on the reader
    url: str


def chapter_url(chapter: int) -> str:
    return f"{BASE_URL}/chapter-{chapter}/"


def fetch_page_urls(chapter: int, session: cffi_requests.Session | None = None) -> list[PageRef]:
    """Scrape the chapter reader page and return one PageRef per manga page."""
    sess = session or _session(chapter=chapter)
    resp = sess.get(chapter_url(chapter), timeout=30)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "html.parser")
    refs: list[PageRef] = []
    seen: set[str] = set()
    for img in soup.find_all("img"):
        src = img.get("src") or img.get("data-src") or img.get("data-lazy-src")
        if not src:
            continue
        if urlparse(src).netloc != CDN_HOST:
            continue
        if src in seen:
            continue
        seen.add(src)
        refs.append(PageRef(index=len(refs) + 1, url=src))
    return refs


def download_chapter(
    chapter: int,
    out_dir: Path,
    *,
    delay: float = 0.3,
    overwrite: bool = False,
) -> list[Path]:
    """Download every page of ``chapter`` into ``out_dir`` as zero-padded files.

    Writes a ``manifest.json`` next to the images recording source URLs.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    sess = _session(chapter=chapter)
    refs = fetch_page_urls(chapter, session=sess)
    if not refs:
        raise RuntimeError(f"no page images found for chapter {chapter}")

    width = max(3, len(str(len(refs))))
    saved: list[Path] = []
    manifest = {
        "source": chapter_url(chapter),
        "chapter": chapter,
        "count": len(refs),
        "pages": [],
    }
    for ref in tqdm(refs, desc=f"chapter {chapter}", unit="page"):
        stem = f"{ref.index:0{width}d}"
        existing = next((p for p in out_dir.glob(f"{stem}.*") if p.suffix != ".part"), None)
        if existing is not None and not overwrite:
            manifest["pages"].append(
                {"index": ref.index, "file": existing.name, "url": ref.url, "skipped": True}
            )
            saved.append(existing)
            continue
        dest = _download(sess, ref.url, out_dir, stem)
        manifest["pages"].append({"index": ref.index, "file": dest.name, "url": ref.url})
        saved.append(dest)
        time.sleep(delay)

    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2))
    return saved


def _session(chapter: int | None = None) -> cffi_requests.Session:
    referer = chapter_url(chapter) if chapter is not None else BASE_URL + "/"
    s = cffi_requests.Session(impersonate=BROWSER_IMPERSONATE)
    s.headers.update({"Referer": referer})
    return s


_CONTENT_TYPE_EXT = {
    "image/webp": ".webp",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
}


def _download(sess: cffi_requests.Session, url: str, out_dir: Path, stem: str) -> Path:
    r = sess.get(url, timeout=60)
    r.raise_for_status()
    ctype = (r.headers.get("content-type") or "").split(";")[0].strip().lower()
    ext = _CONTENT_TYPE_EXT.get(ctype, ".img")
    dest = out_dir / f"{stem}{ext}"
    tmp = dest.with_suffix(dest.suffix + ".part")
    tmp.write_bytes(r.content)
    tmp.rename(dest)
    return dest
