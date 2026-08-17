"""Downloader for MangaPlus chapters (mangaplus.shueisha.co.jp).

Mirrors the MangaKatana connector's entry point exactly —
``download_chapter(url, out_dir, *, on_progress=None) -> ChapterMeta`` —
so the worker pipeline swaps sources by changing an import.

The canonical identifier for a job is the chapter's **web viewer URL**,
``https://mangaplus.shueisha.co.jp/viewer/{chapter_id}``. That is a real,
openable page rather than a synthetic scheme, which keeps
``CreateChapterRequest.url`` an ordinary URL and leaves ``job_id_for``,
the registry and the storage layout untouched.

Page images are plain WebP behind signed CDN URLs that expire in about a
week. The protocol has a per-page ``encryptionKey`` field for XOR-obscured
images, and older write-ups describe it as always present; measured
against the live API it is empty for every title checked. We honour it
when present and treat its absence as the normal case.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlparse

from svr.download.base import (
    ChapterMeta,
    ChapterNotFoundError,
    InvalidUrlError,
    PageRef,
)
from svr.download.fetch import SessionPool, download_image, fetch_pages
from svr.download.mangaplus.client import MangaPlusClient

VIEWER_HOSTS = frozenset({"mangaplus.shueisha.co.jp", "www.mangaplus.shueisha.co.jp"})

_VIEWER_PATH_RE = re.compile(r"^/viewer/(?P<chapter_id>[0-9]+)/?$")

# The CDN wants the app's identity, not a browser's.
_CDN_HEADERS = {
    "User-Agent": "okhttp/4.12.0",
    "Referer": "https://mangaplus.shueisha.co.jp/",
}


def parse_viewer_url(url: str) -> int:
    """Return the chapter id for a valid viewer URL, else raise.

    Public because the API validates submissions at request time without
    touching the network.
    """
    u = urlparse(url.strip())
    if u.scheme not in {"http", "https"}:
        raise InvalidUrlError(f"URL scheme must be http(s): {url!r}")
    if (u.hostname or "").lower() not in VIEWER_HOSTS:
        raise InvalidUrlError(f"Host is not mangaplus.shueisha.co.jp: {url!r}")
    m = _VIEWER_PATH_RE.match(u.path)
    if not m:
        raise InvalidUrlError(f"Not a MangaPlus viewer path: {u.path!r}")
    return int(m["chapter_id"])


def viewer_url(chapter_id: int) -> str:
    """The canonical URL for a chapter id — the inverse of :func:`parse_viewer_url`."""
    return f"https://mangaplus.shueisha.co.jp/viewer/{chapter_id}"


def normalize_chapter_name(name: str) -> str:
    """Turn the source's own label into the reader's chapter string.

    MangaPlus numbers chapters ``#001``/``#600``; the reader and the job
    metadata elsewhere use bare numbers. Anything that isn't of that
    shape — ``One-Shot``, ``Ex`` — is passed through untouched.
    """
    stripped = name.strip()
    if stripped.startswith("#"):
        body = stripped[1:]
        if body.isdigit():
            return str(int(body))
    return stripped


def download_chapter(
    url: str,
    out_dir: Path,
    *,
    delay: float = 0.3,
    overwrite: bool = False,
    concurrency: int = 6,
    on_progress: Callable[[int, int], None] | None = None,
    client: MangaPlusClient | None = None,
) -> ChapterMeta:
    """Download every page of a MangaPlus chapter.

    Args:
        url: Full viewer URL. Validated by :func:`parse_viewer_url`;
            malformed URLs raise :class:`InvalidUrlError` without a
            network call.
        out_dir: Destination directory (created if missing).
        delay: Minimum seconds between two request *starts*, across all
            workers. 0 disables pacing.
        overwrite: If false, existing image files are kept.
        concurrency: Maximum page fetches in flight.
        on_progress: ``(done, total)`` callback fired as pages complete.
        client: Injectable API client. Defaults to a fresh one that
            registers its own device.

    Returns:
        Chapter metadata (series/chapter/title/page_count).

    Raises:
        InvalidUrlError, SourceUnreachableError, ChapterNotFoundError,
        DownloadFailedError.
    """
    chapter_id = parse_viewer_url(url)
    out_dir.mkdir(parents=True, exist_ok=True)

    owned_client = client is None
    api = client or MangaPlusClient()
    try:
        chapter = api.chapter_pages(chapter_id)
    finally:
        if owned_client:
            api.close()

    refs = [PageRef(index=p.index, url=p.url) for p in chapter.pages]
    keys = {p.index: p.encryption_key for p in chapter.pages}

    sessions = SessionPool(_CDN_HEADERS)
    try:
        entries = fetch_pages(
            refs,
            out_dir,
            sessions=sessions,
            delay=delay,
            overwrite=overwrite,
            concurrency=concurrency,
            on_progress=on_progress,
            downloader=_decrypting_downloader(keys),
        )
    finally:
        sessions.close_all()

    if not entries:
        raise ChapterNotFoundError(f"MangaPlus chapter {chapter_id} produced no pages")

    manifest = {
        "source": url,
        "series_slug": str(chapter.title_id),
        "chapter": normalize_chapter_name(chapter.chapter_name),
        "count": len(entries),
        "pages": entries,
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2))

    return ChapterMeta(
        series=chapter.title_name,
        chapter=normalize_chapter_name(chapter.chapter_name),
        title=chapter.sub_title,
        page_count=len(entries),
    )


def _decrypting_downloader(keys: dict[int, str | None]):
    """Wrap the plain image fetch with the XOR unmasking MangaPlus *may* use.

    Keyed by page index, which the caller recovers from the file stem —
    the downloader signature is fixed by :func:`fetch_pages` and carries
    no page object.
    """

    def _download(sess, url: str, out_dir: Path, stem: str) -> Path:
        dest = download_image(sess, url, out_dir, stem)
        key = keys.get(int(stem))
        if key:
            dest.write_bytes(decrypt_image(dest.read_bytes(), key))
        return dest

    return _download


def decrypt_image(data: bytes, key: str) -> bytes:
    """Undo MangaPlus's XOR masking.

    The key is hex; each byte of the image is XORed with the key byte at
    the same position, cycling. Kept public and separately testable
    because no live title currently exercises it — if Shueisha turns
    encryption back on, this is the code that has to be right.
    """
    key_bytes = bytes.fromhex(key)
    if not key_bytes:
        return data
    return bytes(b ^ key_bytes[i % len(key_bytes)] for i, b in enumerate(data))
