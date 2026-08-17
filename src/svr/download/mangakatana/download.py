"""Downloader for MangaKatana chapters (mangakatana.com).

The chapter reader page ships a JS array ``var thzq = [ 'url1', 'url2', ... ]``
containing the ordered CDN URLs for every page. The visible ``<img>`` tags are
lazy-loaded (``src="#"``), so scraping ``src``/``data-src`` is a dead end —
parse the JS array instead.

Like the ``mha`` source, the CDN (``i1.mangakatana.com``) is fronted by
Cloudflare and TLS-fingerprints clients. We use ``curl_cffi`` with Chrome
impersonation and pin ``Referer`` to the chapter URL.

Public API::

    download_chapter(url, out_dir, *, on_progress=None) -> ChapterMeta

``on_progress`` is invoked as ``on_progress(done, total)`` after each page is
saved, which the API layer forwards into SSE status updates. ``done`` is a
count of completed pages, not a page index — pages are fetched concurrently,
so they do not complete in order.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlparse

from bs4 import BeautifulSoup  # noqa: F401 — reserved for future metadata parsing

from svr.download.base import (
    ChapterMeta,
    ChapterNotFoundError,
    InvalidUrlError,
    PageRef,
    SourceError,
    SourceUnreachableError,
)
from svr.download.fetch import SessionPool, fetch_pages

BROWSER_IMPERSONATE = "chrome"

# Historical name, kept because it reads better at the call site here.
# The concrete errors are shared with every other connector, so
# ``except MangaKatanaError`` still catches all of them.
MangaKatanaError = SourceError

# Path shape: /manga/{slug}/c{chapter}[/optional trailing]
_CHAPTER_PATH_RE = re.compile(
    r"^/manga/(?P<slug>[a-z0-9._-]+)/c(?P<chapter>[0-9]+(?:\.[0-9]+)?(?:v[0-9]+)?)/?$"
)

# The reader page defines multiple JS URL arrays for CDN failover
# (``thzq``, ``ytaw``, sometimes more). ``thzq`` is the canonical, full-length
# list — the others tend to be single-page previews. Prefer ``thzq`` and fall
# back to the longest array we can find.
_JS_ARRAY_RE = re.compile(
    r"var\s+(?P<name>[a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*\[(?P<body>[^\]]*)\]\s*;"
)
_JS_URL_RE = re.compile(r"['\"](https?://[^'\"]+)['\"]")

_TITLE_RE = re.compile(r"<title>([^<]+)</title>", re.IGNORECASE)
# Site title format observed: "Chapter {N}[: {Title}] - {Series}"
_TITLE_SPLIT_RE = re.compile(
    r"^Chapter\s+(?P<chapter>[^:\s-]+)(?::\s*(?P<title>.+?))?\s*-\s*(?P<series>.+)$"
)


def parse_chapter_url(url: str) -> tuple[str, str]:
    """Return ``(slug, chapter)`` for a valid chapter URL, else raise.

    Kept public because the API layer wants to validate at request time
    without touching the network.
    """
    u = urlparse(url.strip())
    if u.scheme not in {"http", "https"}:
        raise InvalidUrlError(f"URL scheme must be http(s): {url!r}")
    if (u.hostname or "").lower() not in {"mangakatana.com", "www.mangakatana.com"}:
        raise InvalidUrlError(f"Host is not mangakatana.com: {url!r}")
    m = _CHAPTER_PATH_RE.match(u.path)
    if not m:
        raise InvalidUrlError(f"Not a MangaKatana chapter path: {u.path!r}")
    return m["slug"], m["chapter"]


def extract_page_urls(html: str) -> list[str]:
    """Extract the ordered list of page image URLs from chapter HTML."""
    best: list[str] = []
    for m in _JS_ARRAY_RE.finditer(html):
        urls = _JS_URL_RE.findall(m.group("body"))
        # Keep only CDN-shaped image URLs so we don't pick up ad/logo arrays.
        urls = [u for u in urls if _looks_like_page_image(u)]
        if m.group("name") == "thzq" and urls:
            return urls
        if len(urls) > len(best):
            best = urls
    return best


def _looks_like_page_image(url: str) -> bool:
    host = urlparse(url).hostname or ""
    if not host.endswith("mangakatana.com"):
        return False
    # Chapter pages are typed images; anything else is chrome.
    return url.rsplit(".", 1)[-1].lower() in {"jpg", "jpeg", "webp", "png"}


def extract_meta(html: str, slug: str, chapter: str, page_count: int) -> ChapterMeta:
    """Pull series / chapter / title from the page ``<title>``.

    Falls back to the URL slug + chapter number if the title tag is
    missing or doesn't match the expected shape — the download can still
    proceed, the frontend just gets less pretty labels.
    """
    m = _TITLE_RE.search(html)
    if m:
        parsed = _TITLE_SPLIT_RE.match(m.group(1).strip())
        if parsed:
            return ChapterMeta(
                series=parsed["series"].strip(),
                chapter=parsed["chapter"].strip() or chapter,
                title=(parsed["title"] or None),
                page_count=page_count,
            )
    return ChapterMeta(series=slug, chapter=chapter, title=None, page_count=page_count)


def download_chapter(
    url: str,
    out_dir: Path,
    *,
    delay: float = 0.3,
    overwrite: bool = False,
    concurrency: int = 6,
    on_progress: Callable[[int, int], None] | None = None,
) -> ChapterMeta:
    """Download every page from a MangaKatana chapter URL.

    Pages are fetched concurrently. This is the dominant win on a
    chapter of any size: page fetches are almost entirely network wait,
    so issuing several at once collapses a sum of round-trips into
    roughly the slowest one. ``delay`` still bounds how *fast* requests
    leave — see below — so the source sees a higher request rate, not an
    unbounded one. Six in flight is what a browser opens per host, which
    is the load this CDN is already built for.

    Args:
        url: Full chapter URL. Validated against
            :func:`parse_chapter_url`; malformed URLs raise
            :class:`InvalidUrlError` immediately.
        out_dir: Destination directory (created if missing).
        delay: Minimum seconds between two request *starts*, enforced
            across all workers. Caps the request rate at ``1/delay``
            independently of ``concurrency``. 0 disables pacing.
        overwrite: If false, existing image files are kept.
        concurrency: Maximum page fetches in flight. 1 restores the
            fully serial behaviour.
        on_progress: Optional ``(done, total)`` callback fired as pages
            complete. ``done`` counts completed pages and rises
            monotonically; it is not the page index, because pages
            finish out of order.

    Returns:
        Chapter metadata (series/chapter/title/page_count).

    Raises:
        InvalidUrlError, SourceUnreachableError, ChapterNotFoundError,
        DownloadFailedError.
    """
    slug, chapter = parse_chapter_url(url)
    out_dir.mkdir(parents=True, exist_ok=True)

    sessions = SessionPool({"Referer": url}, impersonate=BROWSER_IMPERSONATE)
    try:
        return _download_pages(
            url=url,
            slug=slug,
            chapter=chapter,
            out_dir=out_dir,
            sessions=sessions,
            delay=delay,
            overwrite=overwrite,
            concurrency=concurrency,
            on_progress=on_progress,
        )
    finally:
        sessions.close_all()


def _download_pages(
    *,
    url: str,
    slug: str,
    chapter: str,
    out_dir: Path,
    sessions: SessionPool,
    delay: float,
    overwrite: bool,
    concurrency: int,
    on_progress: Callable[[int, int], None] | None,
) -> ChapterMeta:
    """Body of :func:`download_chapter`, minus session lifetime."""
    try:
        resp = sessions.get().get(url, timeout=30)
        resp.raise_for_status()
    except Exception as e:
        raise SourceUnreachableError(f"failed to fetch {url}: {e}") from e

    page_urls = extract_page_urls(resp.text)
    if not page_urls:
        raise ChapterNotFoundError(
            f"no page image list found on {url} — chapter may have been "
            f"removed or the site layout changed"
        )

    refs = [PageRef(index=i + 1, url=u) for i, u in enumerate(page_urls)]
    entries = fetch_pages(
        refs,
        out_dir,
        sessions=sessions,
        delay=delay,
        overwrite=overwrite,
        concurrency=concurrency,
        on_progress=on_progress,
    )

    manifest = {
        "source": url,
        "series_slug": slug,
        "chapter": chapter,
        "count": len(refs),
        "pages": entries,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2))
    return extract_meta(resp.text, slug, chapter, page_count=len(refs))
