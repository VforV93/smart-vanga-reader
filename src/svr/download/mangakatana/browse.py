"""Browsing MangaKatana: search results and book (series) pages.

MangaKatana publishes no API of any kind — not even a private one like
MangaPlus's app endpoints. Discovery is server-rendered HTML, so this
module is a scraper, with the fragility that implies: every selector here
is observed markup, not a contract. Each parser degrades to "skip the row
I couldn't read" rather than raising, so one changed class name costs a
field instead of the whole feature.

Four site behaviours drive the shape of this module:

* **An empty body means "too fast", not "no results".** The site answers
  a request it considers too soon after the last one with HTTP 200 and
  zero bytes. Measured: six back-to-back searches returned one real page
  and five empties; the same six spaced four seconds apart all returned
  pages. This is worth stating loudly because the obvious reading of an
  empty body — nothing matched — is both wrong and quiet, and caching it
  would pin "no results" onto a good query for the whole TTL.
  :meth:`KatanaBrowser._get` raises instead, which both surfaces it as a
  retryable 503 and keeps it out of the cache.
* **A genuine no-match returns a full page with no cards.** ~64 KB of
  chrome, a real ``<title>``, and zero ``#book_list .item`` — that, not
  an empty body, is what nothing-found looks like, and it falls out of
  the parsers as an empty list. (A near-miss query often does not even
  get that far: the site fuzzy-matches, so a typo tends to come back with
  "did you mean" results rather than nothing.)
* **A single match redirects.** ``/?search=<q>`` normally renders a list
  of ``#book_list .item`` cards, but when exactly one series matches the
  site 302s straight to that series' book page. Following redirects and
  then checking the *final* URL is the only way to tell the two apart, so
  :meth:`KatanaBrowser.search` inspects it and parses accordingly. A book
  page for a series that does not exist, by contrast, is a real 404.
* **Chapters are listed newest-first.** Book pages put the latest chapter
  at the top. :attr:`KatanaTitleDetail.chapters` reverses that to
  oldest-first, matching the MangaPlus connector so the API's two sources
  agree on ordering.
* **Search cards name no author; the dropdown does.** A
  ``#book_list .item`` carries cover, status, genres, summary and three
  recent chapters, and nothing about who drew the thing. The site's own
  search-bar dropdown does name authors, from an undocumented ``POST /``
  taking ``{s, search_by}`` that answers with a bare fragment of
  ``.item`` cards — the same slugs as the search page, so the two join
  cleanly. What it cannot be is a *second* request on the search path:
  the throttle above counts it, and the pair "search page, then
  dropdown" was measured empty at gaps of 0s, 1s and 2s, across one
  shared session and two separate ones. Nor can it replace the search
  page, whose status and recent-chapter list the reader renders and the
  fragment omits. So the dropdown is fetched *after the fact* instead —
  see :meth:`KatanaBrowser.enrich_search`.

The author is therefore *late*, and late only for the query still on
screen: a search returns as fast as it always did, and the byline lands
in the cached copy a few seconds later, in time for the reader's
follow-up fetch. :meth:`KatanaBrowser.search` documents that bargain
and :meth:`KatanaBrowser._schedule_enrichment` the newest-wins rule
that keeps a burst of typing from burying it;
:data:`ENRICH_DELAY_SECONDS` is the number it turns on.

It is also *partial*, and permanently so. The dropdown answers with five
cards and only five: measured against a twenty-result query, adding
``limit``/``count``/``per_page``/``n``/``num``/``rows``/``page`` changed
the response by not one byte, and no other server-rendered list on the
site — the search page, author-mode search, the manga directory, the
advanced genre filter — carries an author at all. (The five do come back
in the search page's own order, so what a reader sees is the top of the
list credited and the tail not.) The one lever left is not to re-ask:
:class:`_AuthorMemo` keeps every credit the browser has ever parsed,
from dropdowns and from book pages alike, so coverage accumulates
towards the series people actually open.

Chapter URLs are taken verbatim from the page rather than rebuilt from a
slug and a number: the site's own href is by definition the one that
works, and it is exactly what :func:`~svr.download.mangakatana.download.
parse_chapter_url` accepts, so a browsed chapter can be submitted for
download unchanged.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Any
from urllib.parse import urlparse

from bs4 import BeautifulSoup
from bs4.element import Tag

from svr.download.base import (
    ChapterNotFoundError,
    SourceError,
    SourceUnreachableError,
)
from svr.download.fetch import SessionPool
from svr.download.mangakatana.download import (
    BROWSER_IMPERSONATE,
    InvalidUrlError,
    parse_chapter_url,
)

logger = logging.getLogger(__name__)

SEARCH_URL = "https://mangakatana.com/"
BOOK_URL_TEMPLATE = "https://mangakatana.com/manga/{slug}"

# The ``search_by`` mode the site's own search bar submits. Both this and
# ``book_name`` match substrings, so this is not what makes a partial
# query work — but it is the mode the site is actually exercised in, and
# staying on the path its users take is the cheapest way to keep working.
SEARCH_MODE = "m_name"

# How long a search result / book page stays usable in memory. Search is
# short because the UI debounces keystrokes into repeat queries and only
# needs them to collapse; book pages are longer because a chapter list
# changes weekly at most.
DEFAULT_SEARCH_TTL_SECONDS = 300.0
BOOK_TTL_SECONDS = 600.0
DEFAULT_CACHE_SIZE = 64
REQUEST_TIMEOUT_SECONDS = 30.0

# How quiet the site has to have been before an author lookup may go out.
# Above the 4s spacing measured to clear the throttle, and below the ~6s
# at which the reader refetches a search — the lookup has to land inside
# that gap to be worth doing at all.
#
# Measured *from the last request of any kind*, not from the search that
# scheduled the lookup, and that distinction is the whole point: a fixed
# delay would fire this into the middle of someone still typing, where it
# would be throttled itself and — worse — throttle their next search. So
# it waits for a lull instead, which is exactly when a user has stopped
# typing and started reading.
ENRICH_DELAY_SECONDS = 4.5

# How long the worker will keep waiting for that lull before it gives up
# on the query it is holding. Only reached while the site is under
# continuous use, when the author is the least valuable thing we could
# spend a request on. Measured from when the wait started rather than
# from any one query, because what it is really waiting out is the
# site's traffic — see _enrich_loop, where the query is only chosen once
# the lull has arrived.
ENRICH_GIVE_UP_SECONDS = 30.0

# Slugs the browser remembers an author for. No expiry — who drew a
# series is not news — so this is sized rather than aged: ~60 bytes an
# entry puts the ceiling around 30 KB, which buys a great many series.
AUTHOR_MEMO_SIZE = 512

# How long shutdown waits for an in-flight lookup to notice and stop.
ENRICH_JOIN_TIMEOUT_SECONDS = 5.0

_BOOK_PATH_RE = re.compile(r"^/manga/(?P<slug>[a-z0-9._-]+)/?$")

# The site's own publishing-status labels, lowercased. Overlaps (but is
# not identical to) MangaPlus's RELEASE_SCHEDULE_STATUS vocabulary: this
# side has "cancelled", that side has "one-shot"; the frontend's status
# renderer covers the union.
_KNOWN_STATUSES = frozenset({"ongoing", "completed", "cancelled", "hiatus"})


# ── Value types ──────────────────────────────────────────────────────────


@dataclass(frozen=True)
class KatanaChapter:
    """One chapter, ready to submit for download."""

    name: str  # the site's own label, e.g. "Chapter 1190: Wailing Void"
    chapter: str  # the number out of the URL, e.g. "1190" or "1053.4"
    viewer_url: str  # taken verbatim from the page
    # The site's own update date, e.g. "Aug-07-2026". Left as written
    # rather than parsed: the format is the site's to change, and nothing
    # downstream does date arithmetic on it.
    released_at: str | None = None


@dataclass(frozen=True)
class KatanaTitle:
    """One series in a search result."""

    slug: str  # e.g. "one-piece.49" — the path segment, id suffix included
    name: str
    cover_url: str | None
    # Every author and artist the page credits, joined with ", " — one
    # string rather than a list, matching MangaPlus's TitleRef.author so
    # the reader renders a byline the same way whichever source it came
    # from. Empty on a search card, which names no author — see the
    # module docstring.
    author: str = ""
    # "ongoing" | "completed" | "cancelled" | "hiatus" | "unknown".
    status: str = "unknown"
    # The newest chapters the search page chose to show — three at time of
    # writing. Empty on a card that listed none.
    latest_chapters: list[KatanaChapter] = field(default_factory=list)


@dataclass(frozen=True)
class KatanaTitleDetail:
    """A book page: the series, plus every chapter, oldest first."""

    title: KatanaTitle
    chapters: list[KatanaChapter]


# ── Parsers ──────────────────────────────────────────────────────────────


def parse_slug(url: str) -> str | None:
    """The series slug in a book URL, or ``None`` if it isn't one.

    Used both to recognise the book page a single-result search redirects
    to and to read a slug off a search card's link.
    """
    m = _BOOK_PATH_RE.match(urlparse(url).path)
    return m["slug"] if m else None


def parse_search_page(html: str) -> list[KatanaTitle]:
    """Every series card on a search-results page.

    Returns an empty list for a real page that lists no cards — the
    site's genuine no-match response — and for a page whose card markup
    we no longer recognise. Callers never hand a *throttled* (empty) body
    here: :meth:`KatanaBrowser._get` raises on those first, precisely so
    they cannot be mistaken for no-match.
    """
    soup = BeautifulSoup(html, "html.parser")
    titles: list[KatanaTitle] = []
    for item in soup.select("#book_list .item"):
        title = _parse_search_item(item)
        if title is not None:
            titles.append(title)
    return titles


def _parse_search_item(item: Tag) -> KatanaTitle | None:
    """One ``#book_list .item`` card, or ``None`` if it has no usable link.

    The link is the only required field: without it there is nothing to
    open, so the card is worthless. Everything else has a fallback.
    """
    link = item.select_one("h3.title a[href]")
    if link is None:
        return None
    slug = parse_slug(link["href"])
    if slug is None:
        return None

    return KatanaTitle(
        slug=slug,
        # The `<span> - Update chapter 1190</span>` next to the anchor is
        # a sibling, not a child, so the anchor's own text is the name.
        name=link.get_text(strip=True),
        cover_url=_cover_url(item),
        status=_status(item.select_one(".status")),
        latest_chapters=_parse_chapter_rows(item.select_one(".chapters")),
    )


def parse_suggestions(html: str) -> dict[str, str]:
    """Authors by slug, from a search-bar dropdown fragment.

    The fragment is a bare run of ``.item`` cards — no ``<html>``, no
    ``#book_list`` wrapper — each naming a series and crediting it. Only
    the credit is read: the fragment also carries a cover and one latest
    chapter, but the search page already supplied better versions of
    both, and this exists purely to fill the one field it cannot.

    Cards with no credit are left out rather than mapped to ``""``, so a
    caller can tell "the site says nobody" from "the site said nothing"
    and leave the existing value alone either way.
    """
    soup = BeautifulSoup(html, "html.parser")
    authors: dict[str, str] = {}
    for item in soup.select(".item"):
        link = item.select_one("a.title[href]")
        if link is None:
            continue
        slug = parse_slug(link["href"])
        if slug is None:
            continue
        credit = _authors(item, ".authors a.author")
        if credit:
            authors[slug] = credit
    return authors


def parse_book_page(html: str) -> KatanaTitleDetail:
    """A series' book page: metadata plus its full chapter list.

    Raises:
        ChapterNotFoundError: the page carries no series heading — what a
            request for a slug that doesn't exist comes back as, since the
            site answers it with something other than a book page.
    """
    soup = BeautifulSoup(html, "html.parser")
    book = soup.select_one("#single_book")
    heading = book.select_one(".info h1.heading") if book else None
    if book is None or heading is None:
        raise ChapterNotFoundError("Not a MangaKatana series page")

    # Newest first on the page; the API contract is oldest first.
    chapters = _parse_chapter_rows(book.select_one(".chapters"))
    chapters.reverse()

    slug = _book_slug(soup, chapters)
    return KatanaTitleDetail(
        title=KatanaTitle(
            slug=slug,
            name=heading.get_text(strip=True),
            cover_url=_cover_url(book),
            author=_authors(book, ".meta .authors a.author"),
            status=_status(book.select_one(".meta .status")),
            latest_chapters=list(reversed(chapters[-3:])),
        ),
        chapters=chapters,
    )


def _book_slug(soup: BeautifulSoup, chapters: list[KatanaChapter]) -> str:
    """The slug this book page is for.

    Read off ``<link rel=canonical>``, which the site emits on every book
    page. A chapter URL carries the same slug, so the chapter list is the
    fallback for a page that ever stops emitting one.
    """
    canonical = soup.select_one("link[rel=canonical][href]")
    if canonical is not None:
        slug = parse_slug(canonical["href"])
        if slug is not None:
            return slug
    for chapter in chapters:
        try:
            return parse_chapter_url(chapter.viewer_url)[0]
        except InvalidUrlError:  # pragma: no cover — the URL already parsed
            continue
    raise ChapterNotFoundError("MangaKatana series page names no series")


def _parse_chapter_rows(container: Tag | None) -> list[KatanaChapter]:
    """Chapter entries under a ``.chapters`` block, in page order.

    The same markup serves both pages: book pages lay each chapter out as
    a table row and search cards as a pair of grid cells, but either way
    the block alternates ``.chapter`` and ``.update_time`` in document
    order. They are paired by position rather than by walking the DOM,
    which is what lets one function read both layouts.

    Pairing is only trusted when the two counts match. A block that ever
    omits a date for one chapter would otherwise shift every later date
    onto the wrong chapter — a wrong date being worse than none, the
    whole block drops its dates instead.
    """
    if container is None:
        return []

    entries = container.select(".chapter")
    dates = container.select(".update_time")
    paired = [d.get_text(strip=True) or None for d in dates]
    if len(paired) != len(entries):
        logger.warning(
            "mangakatana.chapter_dates_unpaired chapters=%d dates=%d",
            len(entries),
            len(dates),
        )
        paired = [None] * len(entries)

    chapters: list[KatanaChapter] = []
    for entry, released_at in zip(entries, paired, strict=True):
        link = entry.select_one("a[href]")
        if link is None:
            continue
        url = link["href"]
        try:
            _, number = parse_chapter_url(url)
        except InvalidUrlError:
            # Not a chapter link — e.g. the "First Chapter" shortcut, or
            # a path shape the download side would refuse anyway. Better
            # dropped here than listed and unopenable.
            logger.debug("mangakatana.skipping_non_chapter_link url=%s", url)
            continue
        chapters.append(
            KatanaChapter(
                name=link.get_text(strip=True),
                chapter=number,
                viewer_url=url,
                released_at=released_at,
            )
        )
    return chapters


def _cover_url(scope: Tag) -> str | None:
    """The cover image, preferring the plain ``<img>`` over ``<source>``.

    Both pages wrap the cover in a ``<picture>`` whose ``<source>`` offers
    avif/webp and whose ``<img>`` carries the jpg. The jpg is the one
    every client can render, and the reader only ever sets it as a ``src``.
    """
    img = scope.select_one("img[src]")
    return img["src"] if img is not None else None


def _authors(scope: Tag, selector: str) -> str:
    """Credit anchors under ``selector``, joined with ", ".

    Takes a selector because the two pages that carry credits nest them
    differently: a book page puts them in a metadata row
    (``.meta .authors``, scoped that tightly because the page also runs a
    "More from author / artist" widget off the same anchor class further
    down), a dropdown card directly in the card (``.authors``).

    Order is the page's own: the site lists the writer before the artist
    where it distinguishes them, and there is no marking to tell which
    is which, so re-ordering could only make it wrong.
    """
    names = [
        text for a in scope.select(selector) if (text := a.get_text(strip=True))
    ]
    return ", ".join(names)


def _status(node: Tag | None) -> str:
    """Publishing status, normalised to lowercase.

    The site puts the label in the element's text *and* in a class
    (``<div class="status ongoing">Ongoing</div>``). The text is read
    because it is the same in both places and survives a class rename.
    """
    if node is None:
        return "unknown"
    label = node.get_text(strip=True).lower()
    return label if label in _KNOWN_STATUSES else "unknown"


# ── Browser ──────────────────────────────────────────────────────────────


def _cache_key(query: str) -> str:
    """What two spellings of the same search share.

    Also what gets sent back to the site for an author lookup: the search
    is case-insensitive, so the normalised form finds the same series,
    and reusing it means two spellings of one search are the same
    scheduled lookup rather than two.
    """
    return query.strip().lower()


class _TtlCache:
    """Bounded map with per-entry expiry, oldest evicted first.

    Bounded because the keys are user-supplied search queries: an
    unbounded dict would let anyone typing in the search box grow the
    API's memory without limit.
    """

    def __init__(self, *, ttl_seconds: float, max_entries: int) -> None:
        self._ttl = ttl_seconds
        self._max = max_entries
        self._entries: dict[str, tuple[float, object]] = {}
        self._lock = threading.Lock()

    def get(self, key: str) -> object | None:
        with self._lock:
            hit = self._entries.get(key)
            if hit is None:
                return None
            stored_at, value = hit
            if time.monotonic() - stored_at > self._ttl:
                del self._entries[key]
                return None
            return value

    def update(self, key: str, rebuild: Callable[[Any], Any]) -> bool:
        """Replace a live entry's value with ``rebuild(value)``.

        Returns False, having done nothing, if the entry has since
        expired or been evicted — which is the answer a late author
        lookup wants: nobody is waiting on that result any more.

        The original timestamp is kept rather than restamped. Refreshing
        an entry because we improved it would let a query that is
        re-searched often outlive its TTL indefinitely on the strength of
        our own background writes.

        ``rebuild`` runs under the lock, so it must be cheap and must not
        call back into the cache.
        """
        with self._lock:
            hit = self._entries.get(key)
            if hit is None:
                return False
            stored_at, value = hit
            if time.monotonic() - stored_at > self._ttl:
                del self._entries[key]
                return False
            self._entries[key] = (stored_at, rebuild(value))
            return True

    def put(self, key: str, value: object) -> None:
        with self._lock:
            # Re-inserting moves the key to the end, which is what makes
            # plain dict order a usable eviction order.
            self._entries.pop(key, None)
            self._entries[key] = (time.monotonic(), value)
            while len(self._entries) > self._max:
                self._entries.pop(next(iter(self._entries)))


class _AuthorMemo:
    """Who drew what, remembered across queries.

    The source will only ever credit five series per search (a server-side
    cap on the dropdown — no parameter raises it, and no other list view
    on the site names an author at all), so a query returning twenty
    results has fifteen it cannot fill from one lookup. What it *can* do
    is stop throwing away the credits it already went and fetched: every
    book page opened, and every dropdown answered, teaches this a few
    more slugs, and any later search that turns one up is credited for
    free. Coverage grows towards the series people actually open, which
    are the ones they search for.

    Bounded, and deliberately not aged: a series does not change author,
    so the only reason to drop an entry is to make room. Eviction is
    oldest-first by insertion, matching :class:`_TtlCache`.
    """

    def __init__(self, *, max_entries: int) -> None:
        self._max = max_entries
        self._entries: dict[str, str] = {}
        self._lock = threading.Lock()

    def remember(self, slug: str, author: str) -> None:
        """Record one credit. Blanks are not worth the space."""
        if not author:
            return
        with self._lock:
            # Re-inserting moves the key to the end, which is what makes
            # plain dict order a usable eviction order.
            self._entries.pop(slug, None)
            self._entries[slug] = author
            while len(self._entries) > self._max:
                self._entries.pop(next(iter(self._entries)))

    def get(self, slug: str) -> str:
        """The credit for ``slug``, or ``""`` if none is remembered."""
        with self._lock:
            return self._entries.get(slug, "")

    def remember_all(self, authors: dict[str, str]) -> None:
        for slug, author in authors.items():
            self.remember(slug, author)

    def fill(self, titles: list[KatanaTitle]) -> list[KatanaTitle]:
        """Credit the titles nothing else could, leaving the rest alone.

        Only ever writes into an empty author. Whatever the caller
        already has came off a page it just fetched, and a page in hand
        beats a memory of one.
        """
        with self._lock:
            filled = []
            for title in titles:
                known = self._entries.get(title.slug, "")
                if title.author or not known:
                    filled.append(title)
                else:
                    filled.append(replace(title, author=known))
            return filled


class KatanaBrowser:
    """Searches MangaKatana and reads its book pages, with a small cache.

    Thread-safe, and long-lived: the API holds one on ``app.state`` and
    calls into it from ``asyncio.to_thread``, so several requests can be
    in flight at once. A ``curl_cffi`` session wraps a single libcurl
    handle that must not be driven from two threads, hence
    :class:`~svr.download.fetch.SessionPool` — one session per thread,
    each keeping its own warm connection. (The download side scopes its
    pool to one chapter because it pins a ``Referer`` per chapter; there
    is no such per-request header here, so this one lives as long as the
    process.)

    Results are cached because the search box debounces into repeat
    queries and a chapter list is worth re-reading weekly at most. Both
    caches are bounded — see :class:`_TtlCache`.

    One daemon thread sits behind the cache filling authors into search
    results after the fact — see :meth:`enrich_search`. There is exactly
    one, not one per query: the lookups it makes are subject to the same
    throttle as everything else, so running two at once would mostly
    throttle each other. It holds one query at a time and the newest
    always wins, which is what keeps a burst of typing from burying the
    query the user actually stopped on — see
    :meth:`_schedule_enrichment`. Because those lookups are capped at
    five results, a third store — :class:`_AuthorMemo` — keeps every
    credit this browser has ever seen, so the answer to one query helps
    the next. It is the only one of the three with no expiry.
    """

    def __init__(
        self,
        *,
        search_ttl_seconds: float = DEFAULT_SEARCH_TTL_SECONDS,
        cache_size: int = DEFAULT_CACHE_SIZE,
        enrich_delay_seconds: float = ENRICH_DELAY_SECONDS,
        author_memo_size: int = AUTHOR_MEMO_SIZE,
    ) -> None:
        self._sessions = SessionPool({}, impersonate=BROWSER_IMPERSONATE)
        self._search_cache = _TtlCache(
            ttl_seconds=search_ttl_seconds, max_entries=cache_size
        )
        self._book_cache = _TtlCache(
            ttl_seconds=BOOK_TTL_SECONDS, max_entries=cache_size
        )
        self._authors = _AuthorMemo(max_entries=author_memo_size)

        self._enrich_delay = enrich_delay_seconds
        # When the site was last touched, by any request on any thread.
        # A plain float: it is only ever a hint about how long to wait,
        # and CPython makes the read and the write atomic on their own.
        #
        # Starts at *now*, not at zero: zero is an eternity ago, so a
        # fresh browser would count as having been quiet forever and let
        # the first background task go out the instant it was queued —
        # ahead of the search that queued it, and without the wait the
        # whole design turns on.
        self._last_request_at = time.monotonic()
        # The one query worth a lookup, or None. A slot rather than a
        # queue — see _schedule_enrichment — and the condition it is
        # guarded by is also how the worker is woken and how close()
        # gets it out of an idle wait.
        self._wanted: str | None = None
        self._wake = threading.Condition()
        self._worker: threading.Thread | None = None
        self._closing = threading.Event()

    def search(self, query: str) -> list[KatanaTitle]:
        """Series matching ``query`` by name.

        A query matching exactly one series redirects to its book page;
        that is detected from the final URL and parsed as one, so the
        caller gets a one-item list either way rather than an empty one.

        **Authors arrive late, or not at all.** The search page names
        none. Any this browser happens to have learned already are filled
        in on the spot from :class:`_AuthorMemo`; for the rest a lookup is
        scheduled, and a caller that asks again a few seconds later gets
        the same list with more bylines on it. This costs the first caller
        nothing — the scheduling is what returns, not the lookup — and a
        result the memo could credit outright skips the lookup entirely.
        The redirect case needs none of it, having parsed a book page,
        which credits its author outright.

        **"A few seconds later" is per user, not per query.** Only the
        most recently searched query is waiting to be looked up, so a
        query typed over and gone before the next lull never gets its
        bylines — see :meth:`_schedule_enrichment`.

        Raises:
            SourceUnreachableError: the site could not be reached.
        """
        key = _cache_key(query)
        cached = self._search_cache.get(key)
        if cached is not None:
            return cached  # type: ignore[return-value]

        resp = self._get(SEARCH_URL, params={"search": query, "search_by": SEARCH_MODE})
        if parse_slug(str(resp.url)) is not None:
            title = parse_book_page(resp.text).title
            self._authors.remember(title.slug, title.author)
            titles = [title]
            self._search_cache.put(key, titles)
        else:
            titles = self._authors.fill(parse_search_page(resp.text))
            self._search_cache.put(key, titles)
            # Nothing to look up when every title is already credited, and
            # nothing to look up for a query that matched nothing.
            if any(not t.author for t in titles):
                self._schedule_enrichment(key)
        return titles

    def enrich_search(self, query: str) -> bool:
        """Fill authors into ``query``'s cached search result.

        Fetches the search-bar dropdown for the same query and merges its
        credits into the cached titles by slug. Returns whether anything
        changed.

        The dropdown answers with at most five cards however many the
        search matched, so the merge also draws on
        :class:`_AuthorMemo` for the rest — the dropdown's answer wins
        where it has one, being the response to this very query, and what
        the browser learned earlier fills in behind it. Both directions:
        the five credits also go *into* the memo, where a later search
        that turns up any of these series can have them for nothing.

        Every failure here is a shrug, not an error: the entry has aged
        out, the site throttled the lookup, the fragment parsed to
        nothing, the slugs did not line up. In each case the cached
        result stays exactly as the search page left it — an author is
        worth a background request and no more than that.

        Called on the worker thread in normal use. Left public because it
        is the whole operation, and reading it as "look up the authors
        for this query, now" is a good deal easier than reading a thread.
        """
        key = _cache_key(query)
        if self._search_cache.get(key) is None:
            return False

        try:
            resp = self._post(SEARCH_URL, data={"s": key, "search_by": SEARCH_MODE})
            authors = parse_suggestions(resp.text)
        except SourceError as e:
            # Overwhelmingly the throttle: this is best-effort work that
            # loses a race it was never guaranteed to win.
            logger.info("mangakatana.enrich_unavailable q=%s %s", key, e)
            return False

        if not authors:
            logger.info("mangakatana.enrich_no_credits q=%s", key)
            return False

        self._authors.remember_all(authors)
        changed = False

        def rebuild(titles: list[KatanaTitle]) -> list[KatanaTitle]:
            nonlocal changed
            merged = []
            for title in titles:
                credit = authors.get(title.slug, "")
                # KatanaTitle is frozen, so this is a new one or the old
                # one — never a mutation of something a caller is holding.
                if credit and credit != title.author:
                    changed = True
                    merged.append(replace(title, author=credit))
                else:
                    merged.append(title)
            # The memo only writes where the dropdown left a blank, so
            # this cannot undo the merge above. Lock ordering: we are
            # inside the cache's lock here and fill() takes the memo's —
            # safe because the memo never calls back into the cache.
            filled = self._authors.fill(merged)
            changed = changed or filled != merged
            return filled

        if not self._search_cache.update(key, rebuild):
            return False
        logger.debug("mangakatana.enriched q=%s changed=%s", key, changed)
        return changed

    def title_detail(self, slug: str) -> KatanaTitleDetail:
        """One series' book page, with every chapter oldest first.

        **The returned slug may not be the one asked for.** A slug is
        ``{name}.{id}`` and the site resolves it on the id alone — ask for
        ``anything-at-all.999`` and it serves series 999 under its real
        name. The slug on the result is read off the page's canonical
        link, so it is always the true one; a caller that stores it gets
        the corrected value rather than the one it guessed with.

        A book page names its author outright, and that is worth more
        than this one call: it is filed in :class:`_AuthorMemo` so that
        later searches turning up the same series can credit it without
        a lookup. Opening a series is the commonest thing a reader does,
        which makes this the memo's best source.

        Raises:
            SourceUnreachableError: the site could not be reached.
            ChapterNotFoundError: no series has that id.
        """
        cached = self._book_cache.get(slug)
        if cached is not None:
            return cached  # type: ignore[return-value]

        resp = self._get(BOOK_URL_TEMPLATE.format(slug=slug))
        detail = parse_book_page(resp.text)
        self._authors.remember(detail.title.slug, detail.title.author)
        self._book_cache.put(slug, detail)
        return detail

    # ── Background author lookups ────────────────────────────────────

    def _schedule_enrichment(self, key: str) -> None:
        """Make ``key`` the query the worker looks up next.

        **Newest wins, and only one query is ever waiting.** Someone
        looking for One Punch Man searches several times on the way —
        "one", "onep", "onepu" — each a cache entry of its own, and only
        the last still on screen when they stop. A queue would spend the
        first lull on "one", the next on "onep", and reach the query
        that matters one lull per keystroke later, by which time the
        client has asked its last time and given up. So a new query
        *replaces* the one waiting instead of falling in behind it.

        What it replaces is dropped, not deferred, and that is the right
        trade: nobody refetches a prefix, so its cached result would
        have been credited and never read.

        Never blocks and never raises: this runs on the request path, and
        a search must not be made slower — or failed — by the optional
        thing happening after it.
        """
        with self._wake:
            if self._closing.is_set():
                return
            if self._wanted is not None and self._wanted != key:
                logger.debug(
                    "mangakatana.enrich_superseded q=%s by=%s", self._wanted, key
                )
            self._wanted = key
            self._ensure_worker()
            self._wake.notify()

    def _ensure_worker(self) -> None:
        """Start the worker on first use. Caller holds ``_wake``."""
        if self._worker is None:
            self._worker = threading.Thread(
                target=self._enrich_loop,
                name="katana-enrich",
                daemon=True,
            )
            self._worker.start()

    def _enrich_loop(self) -> None:
        """Look up whatever is wanted, one query at a time, in the lulls."""
        while not self._closing.is_set():
            with self._wake:
                while self._wanted is None and not self._closing.is_set():
                    self._wake.wait()
                if self._closing.is_set():
                    return

            # The lull is waited out holding neither the lock nor the
            # query, and the slot is read only once the request is about
            # to go out. That ordering is what makes newest-wins work
            # for the case it exists for: a user typing through the wait
            # replaces what is wanted several times over, and the one
            # request this spends goes to whatever they stopped on.
            quiet = self._await_quiet()
            with self._wake:
                key, self._wanted = self._wanted, None

            if key is None:
                continue  # close() emptied the slot while we waited
            if not quiet:
                logger.info("mangakatana.enrich_abandoned q=%s", key)
                continue

            try:
                self.enrich_search(key)
            except Exception:
                # This thread outlives every request that feeds it, so one
                # lookup that somehow explodes must not take the rest with
                # it. enrich_search swallows the expected failures already.
                logger.exception("mangakatana.enrich_crashed q=%s", key)

    def _await_quiet(self) -> bool:
        """Block until the site has been idle for the throttle window.

        False if that never happened before
        :data:`ENRICH_GIVE_UP_SECONDS`, or if the browser is closing —
        either way the caller should skip the lookup rather than spend a
        request that will come back throttled.
        """
        deadline = time.monotonic() + ENRICH_GIVE_UP_SECONDS
        while not self._closing.is_set():
            now = time.monotonic()
            ready_at = self._last_request_at + self._enrich_delay
            if now >= ready_at:
                return True
            if now >= deadline:
                return False
            # Waiting on the close event rather than sleeping, so that
            # shutdown does not have to sit through the full window.
            self._closing.wait(min(ready_at, deadline) - now)
        return False

    # ── Transport ────────────────────────────────────────────────────

    def _get(self, url: str, *, params: dict[str, str] | None = None):
        return self._request("GET", url, params=params)

    def _post(self, url: str, *, data: dict[str, str]):
        # The dropdown is only ever requested by the site's own jQuery,
        # so it is asked for the way jQuery asks. Nothing observed
        # requires these headers; sending them costs nothing and keeps
        # this request from being the odd one out in a log.
        return self._request(
            "POST",
            url,
            data=data,
            headers={
                "X-Requested-With": "XMLHttpRequest",
                "Referer": SEARCH_URL,
            },
        )

    def _request(self, method: str, url: str, **kwargs):
        """One request, with failures typed for the pipeline.

        A 404 is separated out because the site really does return one
        for a series it has never heard of, and that is a "no such
        series", not an outage — lumping it in with transport failures
        would answer a bad slug with a 503 telling the user to retry
        something that will never work.
        """
        try:
            resp = self._sessions.get().request(
                method, url, timeout=REQUEST_TIMEOUT_SECONDS, **kwargs
            )
        except Exception as e:
            raise SourceUnreachableError(f"failed to fetch {url}: {e}") from e
        finally:
            # Stamped even on failure: a request that died still went out,
            # and the throttle counts the ones it refused too.
            self._last_request_at = time.monotonic()

        if resp.status_code == 404:
            raise ChapterNotFoundError(f"MangaKatana has no such series: {url}")
        try:
            resp.raise_for_status()
        except Exception as e:
            raise SourceUnreachableError(f"failed to fetch {url}: {e}") from e

        # An empty body is how the site says "too fast" — see the module
        # docstring. It is never a legitimate response: the smallest real
        # page here is tens of kilobytes. Typed as unreachable so it maps
        # to a 503 the client is told to retry, and — because this raises
        # rather than returns — it never reaches the cache.
        if not resp.text:
            raise SourceUnreachableError(
                f"MangaKatana served an empty body for {url} — rate limited"
            )
        return resp

    def close(self) -> None:
        """Stop the worker, then drop the sessions.

        In that order: the worker holds a session of its own, and closing
        it from underneath a request in flight is how you get a crash in
        a shutdown path.
        """
        self._closing.set()
        with self._wake:
            worker, self._worker = self._worker, None
            self._wanted = None
            # The worker may be parked waiting for something to look up,
            # where the close event alone would never reach it.
            self._wake.notify_all()
        if worker is not None:
            worker.join(timeout=ENRICH_JOIN_TIMEOUT_SECONDS)
        self._sessions.close_all()
