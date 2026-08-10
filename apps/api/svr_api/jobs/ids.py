"""URL normalization + deterministic jobId derivation (§4.9).

Kept minimal and dependency-free so it can be reused everywhere a
``jobId`` needs to be resolved from a URL — POST /chapters, tests, and
any future admin tooling.
"""

from __future__ import annotations

import hashlib
from urllib.parse import urlparse, urlunparse

from svr.download.mangakatana import InvalidUrlError, parse_chapter_url


def normalize_url(raw: str, allowed_hosts: set[str]) -> str:
    """Return a canonical form of ``raw`` — enforces host allowlist and
    the MangaKatana chapter path shape.

    Raises :class:`svr.download.mangakatana.InvalidUrlError` for anything
    that shouldn't be turned into a job.
    """
    parse_chapter_url(raw)  # shape check (path)
    u = urlparse(raw.strip())
    host = (u.hostname or "").lower()
    if host not in allowed_hosts:
        raise InvalidUrlError(f"Host not allowed: {host!r}")
    return urlunparse(("https", host, u.path.rstrip("/"), "", "", ""))


def job_id_for(normalized_url: str) -> str:
    """16 hex chars from SHA-1(normalized_url). Short enough to fit in a
    URL, long enough to avoid collision in any plausible library size.
    """
    return hashlib.sha1(normalized_url.encode()).hexdigest()[:16]
