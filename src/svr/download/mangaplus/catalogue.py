"""In-process cache of the MangaPlus title list.

MangaPlus has no query endpoint. The app downloads the whole searchable
title list and filters it locally, so search here means "hold the
catalogue and match against it".

**Refresh policy is lazy, not scheduled.** The catalogue is re-fetched on
*access* when the copy in hand is older than the TTL. An idle
deployment therefore does no work at all: nobody searching means nobody
paying for a refresh, however stale it gets. The first search after the
TTL expires pays one fetch (~400–600 KB) and everyone after it is served
from memory. A background timer would instead wake up hourly forever to
keep a list fresh that nobody is reading.

If a refresh fails, the previous catalogue is served and the failure is
logged. A stale title list still resolves every chapter correctly — only
brand-new series are missing — so failing the search instead would trade
a small inaccuracy for a total outage.

This cache lives in the API process, which invariant §9 already pins to a
single instance for the job queue. A second instance would simply hold a
second copy; correctness does not depend on there being one.
"""

from __future__ import annotations

import logging
import threading
import time
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass

from svr.download.mangaplus.client import MangaPlusClient, TitleRef

logger = logging.getLogger(__name__)

DEFAULT_TTL_SECONDS = 3600.0


@dataclass(frozen=True)
class CatalogueStats:
    """What the cache currently holds — for /health and debugging."""

    title_count: int
    age_seconds: float | None  # None when never loaded
    last_error: str | None


class TitleCatalogue:
    """Thread-safe, TTL-refreshed view of the MangaPlus title list."""

    def __init__(
        self,
        client_factory: Callable[[], MangaPlusClient],
        *,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
    ) -> None:
        self._client_factory = client_factory
        self._ttl = ttl_seconds
        self._titles: list[TitleRef] = []
        self._loaded_at: float | None = None
        self._last_error: str | None = None
        # Held across the network fetch on purpose: a stampede of first
        # searches should produce one download, not one per caller.
        self._lock = threading.Lock()

    # ── cache management ─────────────────────────────────────────────

    def _is_stale(self) -> bool:
        return (
            self._loaded_at is None
            or (time.monotonic() - self._loaded_at) > self._ttl
        )

    def ensure_fresh(self) -> None:
        """Refresh if the held copy is older than the TTL.

        Called at the top of every read. Cheap when warm: one clock
        comparison under a lock.
        """
        with self._lock:
            if not self._is_stale():
                return
            had_previous = bool(self._titles)
            try:
                client = self._client_factory()
                try:
                    titles = client.fetch_catalogue()
                finally:
                    client.close()
            except Exception as e:
                self._last_error = f"{type(e).__name__}: {e}"
                logger.warning("catalogue.refresh_failed %s", self._last_error)
                if had_previous:
                    # Keep serving what we have, but let the next request
                    # try again rather than pinning the stale copy for a
                    # further TTL.
                    return
                raise
            self._titles = titles
            self._loaded_at = time.monotonic()
            self._last_error = None
            logger.info("catalogue.refreshed titles=%d", len(titles))

    def warm(self) -> None:
        """Load the catalogue at startup, ignoring failure.

        Startup must not depend on a third-party API being up; the first
        search will retry.
        """
        try:
            self.ensure_fresh()
        except Exception:
            logger.warning("catalogue.warm_failed — first search will retry")

    def stats(self) -> CatalogueStats:
        with self._lock:
            age = None if self._loaded_at is None else time.monotonic() - self._loaded_at
            return CatalogueStats(len(self._titles), age, self._last_error)

    # ── reads ────────────────────────────────────────────────────────

    def search(
        self, query: str, *, language: str = "eng", limit: int = 40
    ) -> list[TitleRef]:
        """Titles matching ``query``, best match first.

        Matching is accent- and case-insensitive over title and author.
        Ranking is deliberately crude — exact, then prefix, then
        substring — because the catalogue is small enough that anything
        cleverer would be unmeasurable.
        """
        self.ensure_fresh()
        needle = fold(query)
        if not needle:
            return []

        with self._lock:
            candidates = [t for t in self._titles if t.language == language]

        scored: list[tuple[int, str, TitleRef]] = []
        for title in candidates:
            name = fold(title.name)
            if needle == name:
                rank = 0
            elif name.startswith(needle):
                rank = 1
            elif needle in name:
                rank = 2
            elif needle in fold(title.author):
                rank = 3
            else:
                continue
            scored.append((rank, name, title))

        scored.sort(key=lambda row: (row[0], row[1]))
        return [title for _, _, title in scored[:limit]]

    def get(self, title_id: int) -> TitleRef | None:
        self.ensure_fresh()
        with self._lock:
            return next((t for t in self._titles if t.title_id == title_id), None)


def fold(text: str) -> str:
    """Casefold and strip accents so 'Jujutsu' matches 'Jūjutsu'.

    Public because the API's catalog search matches the same way, and two
    copies of this would drift into two different notions of "matches".
    """
    decomposed = unicodedata.normalize("NFKD", text or "")
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    return stripped.casefold().strip()
