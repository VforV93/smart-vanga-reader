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

import contextlib
import json
import re
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from bs4 import BeautifulSoup  # noqa: F401 — reserved for future metadata parsing
from curl_cffi import requests as cffi_requests

BROWSER_IMPERSONATE = "chrome"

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


@dataclass(frozen=True)
class PageRef:
    index: int  # 1-based
    url: str


@dataclass(frozen=True)
class ChapterMeta:
    series: str
    chapter: str  # always a string ("12", "12.5", "1v2")
    title: str | None
    page_count: int


class MangaKatanaError(Exception):
    """Base for all connector errors. Callers should catch subclasses."""


class InvalidUrlError(MangaKatanaError):
    """URL host/path does not look like a MangaKatana chapter page."""


class SourceUnreachableError(MangaKatanaError):
    """Network / DNS / TLS failure reaching mangakatana.com or its CDN."""


class ChapterNotFoundError(MangaKatanaError):
    """Page loaded but contained no scrapeable page-image list."""


class DownloadFailedError(MangaKatanaError):
    """A page image request failed after the chapter list was resolved."""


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

    sessions = _SessionPool(referer=url)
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
    sessions: _SessionPool,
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
    total = len(refs)
    width = max(3, len(str(total)))

    # Entries are collected by index and emitted in page order at the
    # end — completion order is not page order once fetches overlap.
    entries: dict[int, dict] = {}
    done = 0
    report_lock = threading.Lock()

    def _completed(index: int, entry: dict) -> None:
        nonlocal done
        with report_lock:
            entries[index] = entry
            done += 1
            current = done
        if on_progress is not None:
            on_progress(current, total)

    gate = _RequestGate(delay)

    def _fetch(ref: PageRef) -> None:
        stem = f"{ref.index:0{width}d}"
        existing = next(
            (p for p in out_dir.glob(f"{stem}.*") if p.suffix != ".part"), None
        )
        if existing is not None and not overwrite:
            _completed(
                ref.index,
                {"index": ref.index, "file": existing.name, "url": ref.url, "skipped": True},
            )
            return
        gate.wait_turn()
        try:
            dest = _download_one(sessions.get(), ref.url, out_dir, stem)
        except Exception as e:
            raise DownloadFailedError(
                f"failed to download page {ref.index}/{total} from {ref.url}: {e}"
            ) from e
        _completed(ref.index, {"index": ref.index, "file": dest.name, "url": ref.url})

    workers = max(1, min(concurrency, total))
    if workers == 1:
        for ref in refs:
            _fetch(ref)
    else:
        with ThreadPoolExecutor(
            max_workers=workers, thread_name_prefix="mk-download"
        ) as pool:
            futures = [pool.submit(_fetch, ref) for ref in refs]
            try:
                for fut in futures:
                    fut.result()
            finally:
                # The first failure is the one we report; stop paying for
                # pages nobody will read. Already-running fetches finish.
                for fut in futures:
                    fut.cancel()

    manifest = {
        "source": url,
        "series_slug": slug,
        "chapter": chapter,
        "count": total,
        "pages": [entries[i] for i in sorted(entries)],
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2))
    return extract_meta(resp.text, slug, chapter, page_count=total)


# ── internals ────────────────────────────────────────────────────────────

def _session(referer: str) -> cffi_requests.Session:
    s = cffi_requests.Session(impersonate=BROWSER_IMPERSONATE)
    s.headers.update({"Referer": referer})
    return s


class _SessionPool:
    """One session per worker thread, scoped to a single chapter.

    A ``curl_cffi`` session wraps one libcurl handle, which is not safe
    to drive from several threads at once. Per-thread sessions also keep
    a warm connection to the CDN each, instead of contending for one.

    Scoped per call, not per process: ``Referer`` is pinned to the
    chapter URL, so a cache that outlived the call would hand the next
    chapter a session pointing at the previous one. :meth:`close_all`
    then returns the handles rather than leaving them for the GC, which
    matters in a worker that runs for weeks.
    """

    def __init__(self, referer: str) -> None:
        self._referer = referer
        self._local = threading.local()
        self._all: list[cffi_requests.Session] = []
        self._lock = threading.Lock()

    def get(self) -> cffi_requests.Session:
        sess = getattr(self._local, "session", None)
        if sess is None:
            sess = _session(self._referer)
            self._local.session = sess
            with self._lock:
                self._all.append(sess)
        return sess

    def close_all(self) -> None:
        with self._lock:
            sessions, self._all = self._all, []
        for sess in sessions:
            # Best-effort teardown: a handle that refuses to close is not
            # a reason to fail a chapter that already downloaded.
            with contextlib.suppress(Exception):
                sess.close()


class _RequestGate:
    """Lets at most one request start every ``delay`` seconds.

    Concurrency decides how many fetches are *in flight*; this decides
    how fast new ones may *leave*. Keeping the two separate is what lets
    the fetches overlap without the source seeing a burst — the old
    serial loop slept between requests, which capped the rate as a side
    effect of capping concurrency to one.
    """

    def __init__(self, delay: float) -> None:
        self._delay = max(0.0, delay)
        self._lock = threading.Lock()
        self._next_at = 0.0

    def wait_turn(self) -> None:
        if not self._delay:
            return
        # Sleeping under the lock is the point: it serialises the
        # departures themselves, so N workers cannot each decide they
        # are the one allowed to go now.
        with self._lock:
            now = time.monotonic()
            wait = self._next_at - now
            if wait > 0:
                time.sleep(wait)
                now = self._next_at
            self._next_at = now + self._delay


_CONTENT_TYPE_EXT = {
    "image/webp": ".webp",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
}


def _download_one(
    sess: cffi_requests.Session, url: str, out_dir: Path, stem: str
) -> Path:
    r = sess.get(url, timeout=60)
    r.raise_for_status()
    ctype = (r.headers.get("content-type") or "").split(";")[0].strip().lower()
    # Fall back to the URL extension if the server didn't send a useful
    # content-type — some CDN paths return application/octet-stream.
    ext = _CONTENT_TYPE_EXT.get(ctype)
    if ext is None:
        url_ext = "." + url.rsplit(".", 1)[-1].lower().split("?")[0]
        ext = url_ext if url_ext in {".jpg", ".jpeg", ".webp", ".png", ".gif"} else ".img"
    dest = out_dir / f"{stem}{ext}"
    tmp = dest.with_suffix(dest.suffix + ".part")
    tmp.write_bytes(r.content)
    tmp.rename(dest)
    return dest
