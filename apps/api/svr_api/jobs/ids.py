"""URL normalization + deterministic jobId derivation (§4.9).

Kept minimal and dependency-free so it can be reused everywhere a
``jobId`` needs to be resolved from a URL — POST /chapters, tests, and
any future admin tooling.

Two sources are recognised. MangaPlus is the one the web UI drives;
MangaKatana is retained so a submission that used to work still does.
Dispatch is by host, and each connector validates its own path shape —
this module knows which connector owns a host and nothing more.
"""

from __future__ import annotations

import hashlib
from urllib.parse import urlparse, urlunparse

from svr.download.base import InvalidUrlError
from svr.download.mangakatana import parse_chapter_url
from svr.download.mangaplus import VIEWER_HOSTS, parse_viewer_url


def normalize_url(raw: str, allowed_hosts: set[str]) -> str:
    """Return a canonical form of ``raw``.

    Enforces the host allowlist and the owning connector's path shape.
    Raises :class:`svr.download.base.InvalidUrlError` for anything that
    shouldn't be turned into a job.
    """
    u = urlparse(raw.strip())
    host = (u.hostname or "").lower()
    if host not in allowed_hosts:
        raise InvalidUrlError(f"Host not allowed: {host!r}")

    # Shape check, delegated to whichever connector owns the host.
    if host in VIEWER_HOSTS:
        parse_viewer_url(raw)
    else:
        parse_chapter_url(raw)

    return urlunparse(("https", host, u.path.rstrip("/"), "", "", ""))


def job_id_for(normalized_url: str) -> str:
    """16 hex chars from SHA-1(normalized_url). Short enough to fit in a
    URL, long enough to avoid collision in any plausible library size.
    """
    return hashlib.sha1(normalized_url.encode()).hexdigest()[:16]
