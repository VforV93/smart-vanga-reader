"""Tests for the MangaKatana browse scrapers.

The parsers run against real page HTML frozen under ``fixtures/``:
``mangakatana_search.html`` is a multi-result query ("one piece"),
``mangakatana_book.html`` is the One Piece book page, and
``mangakatana_suggest.html`` is the search-suggestion fragment the
author enrichment reads. Scraping is only as
good as the markup it was written against, so the assertions here are
deliberately about the *shape* the site actually served — if a selector
rots, these fail rather than the API quietly returning empty lists.

:class:`KatanaBrowser` is driven with the transport faked out: the
redirect-detection, the caching and the error typing are ours, and the
HTTP is not.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from svr.download.base import ChapterNotFoundError, SourceUnreachableError
from svr.download.fetch import SessionPool
from svr.download.mangakatana import (
    KatanaBrowser,
    parse_book_page,
    parse_search_page,
    parse_slug,
    parse_suggestions,
)

_FIXTURES = Path(__file__).parent / "fixtures"


def _book_page(authors: str, slug: str = "x.1") -> str:
    """The smallest thing ``parse_book_page`` accepts, around one row.

    The One Piece fixture credits a single author, so the multi-credit
    join has no real page to be read off. This keeps that case to the
    markup under test instead of freezing a second 300 KB page for it.

    ``slug`` is what the canonical link claims, which is how a test gets
    more than one distinct series out of one page shape.
    """
    return f"""
    <html><head>
      <link rel="canonical" href="https://mangakatana.com/manga/{slug}">
    </head><body>
      <div id="single_book">
        <div class="info"><h1 class="heading">X</h1></div>
        <ul class="meta">
          <li>
            <div class="d-cell-small label">Author(s) / Artist(s):</div>
            <div class="d-cell-small value authors">{authors}</div>
          </li>
        </ul>
      </div>
    </body></html>
    """


def _search_page(*slugs: str) -> str:
    """A results page listing ``slugs`` and nothing else.

    The frozen fixture is the right thing to parse against, but it is
    five fixed series; these tests need to choose which ones a query
    turns up, so they build the one card field the parser requires.
    """
    cards = "".join(
        f'<div class="item"><h3 class="title">'
        f'<a href="https://mangakatana.com/manga/{slug}">{slug}</a>'
        f"</h3></div>"
        for slug in slugs
    )
    return f'<html><body><div id="book_list">{cards}</div></body></html>'


@pytest.fixture(scope="module")
def search_html() -> str:
    return (_FIXTURES / "mangakatana_search.html").read_text()


@pytest.fixture(scope="module")
def book_html() -> str:
    return (_FIXTURES / "mangakatana_book.html").read_text()


@pytest.fixture(scope="module")
def suggest_html() -> str:
    """The search bar's dropdown for the same "one piece" query.

    Captured against the live site alongside the search page, so the two
    fixtures cover the same five series and the join between them is the
    real one rather than one arranged to work.
    """
    return (_FIXTURES / "mangakatana_suggest.html").read_text()


class TestParseSlug:
    def test_book_url(self):
        assert parse_slug("https://mangakatana.com/manga/one-piece.49") == "one-piece.49"

    def test_trailing_slash(self):
        assert parse_slug("https://mangakatana.com/manga/x.1/") == "x.1"

    @pytest.mark.parametrize(
        "url",
        [
            "https://mangakatana.com/",
            "https://mangakatana.com/manga/one-piece.49/c1",  # a chapter, not a book
            "https://mangakatana.com/genre/action",
        ],
    )
    def test_non_book_urls(self, url: str):
        assert parse_slug(url) is None


class TestParseSearchPage:
    def test_reads_every_result_card(self, search_html: str):
        assert len(parse_search_page(search_html)) == 5

    def test_first_result_fields(self, search_html: str):
        title = parse_search_page(search_html)[0]
        assert title.slug == "one-piece.49"
        # The card puts " - Update chapter 1190" in a sibling span; the
        # name must not pick it up.
        assert title.name == "One Piece"
        assert title.status == "ongoing"
        assert title.cover_url == "https://mangakatana.com/imgs/cover/04e/01/dc9fd.jpg"

    def test_cards_name_no_author(self, search_html: str):
        """The search page has no author to give — asserted, not assumed.

        A card carries cover, status, genres, summary and recent
        chapters, and no credit of any kind, so every search result comes
        back with an empty author. This exists so that the day the site
        starts listing one, the parser is told to go and read it.
        """
        assert [t.author for t in parse_search_page(search_html)] == [""] * 5

    def test_status_reflects_the_card(self, search_html: str):
        by_slug = {t.slug: t.status for t in parse_search_page(search_html)}
        assert by_slug["one-piece.49"] == "ongoing"
        assert by_slug["one-piece-episode-ace.13306"] == "completed"

    def test_cards_carry_their_latest_chapters(self, search_html: str):
        latest = parse_search_page(search_html)[0].latest_chapters
        assert [c.chapter for c in latest] == ["1190", "1189", "1188"]
        assert latest[0].name == "Chapter 1190: One Whose Death is Celebrated"
        assert latest[0].released_at == "Aug-07-2026"

    def test_chapter_urls_come_from_the_page(self, search_html: str):
        latest = parse_search_page(search_html)[0].latest_chapters
        assert latest[0].viewer_url == "https://mangakatana.com/manga/one-piece.49/c1190"

    def test_chapter_urls_are_submittable(self, search_html: str):
        """A browsed chapter has to be openable, or browsing is pointless."""
        from svr.download.mangakatana import parse_chapter_url

        for title in parse_search_page(search_html):
            for chapter in title.latest_chapters:
                slug, number = parse_chapter_url(chapter.viewer_url)
                assert slug == title.slug
                assert number == chapter.chapter

    def test_a_real_page_with_no_cards_is_no_results(self):
        """The site's genuine no-match: full page chrome, zero cards.

        Not an empty body — that is the throttle response, and
        ``KatanaBrowser._get`` raises on it before it can reach here.
        """
        html = "<html><body><div id='book_list'></div></body></html>"
        assert parse_search_page(html) == []

    def test_unrecognised_markup_is_no_results(self):
        assert parse_search_page("<html><body><p>hi</p></body></html>") == []


class TestParseSuggestions:
    """The dropdown fragment — the only place a search learns an author."""

    def test_credits_every_card(self, suggest_html: str):
        assert parse_suggestions(suggest_html) == {
            "one-piece.49": "Oda Eiichiro",
            "one-piece-episode-ace.13306": "Boichi, Hamazaki Tatsuya, Hinata Shou",
            "roronoa-zoro-falls-into-the-sea.23391": "Oda Eiichiro, Boichi",
            "doujin-sakka-collection-himegoto.16603": "Himegoto (ketchup)",
            "kimi-no-kakera.15363": "Takahashi Shin",
        }

    def test_keys_match_the_search_page(self, suggest_html: str, search_html: str):
        """The join the enrichment depends on, asserted on real captures.

        Both fixtures came from the same query. If the dropdown ever
        keyed its cards differently from the search page there would be
        nothing to merge, and it would fail silently — every title simply
        keeping the empty author it started with.
        """
        assert set(parse_suggestions(suggest_html)) == {
            t.slug for t in parse_search_page(search_html)
        }

    def test_a_throttled_body_credits_nobody(self):
        """An empty body is the throttle, and must not read as an answer."""
        assert parse_suggestions("") == {}

    def test_unrecognised_markup_credits_nobody(self):
        assert parse_suggestions("<div class='item'><p>hi</p></div>") == {}

    def test_an_uncredited_card_is_left_out(self):
        """Absent is not the same as "nobody" — only one is worth merging."""
        html = (
            '<div class="item"><a href="https://mangakatana.com/manga/x.1" '
            'class="title">X</a></div>'
        )
        assert parse_suggestions(html) == {}


class TestParseBookPage:
    def test_title_fields(self, book_html: str):
        title = parse_book_page(book_html).title
        assert title.slug == "one-piece.49"
        assert title.name == "One Piece"
        assert title.status == "ongoing"
        assert title.cover_url == "https://mangakatana.com/imgs/cover/04e/01/dc9fd.jpg"

    def test_author_comes_from_the_metadata_row(self, book_html: str):
        assert parse_book_page(book_html).title.author == "Oda Eiichiro"

    def test_multiple_credits_are_joined(self):
        html = _book_page(
            '<a class="author" href="/author/boichi.489">Boichi</a>, '
            '<a class="author" href="/author/hamazaki.3165">Hamazaki Tatsuya</a>'
        )
        assert parse_book_page(html).title.author == "Boichi, Hamazaki Tatsuya"

    def test_an_uncredited_series_has_no_author(self):
        assert parse_book_page(_book_page("")).title.author == ""

    def test_lists_every_chapter(self, book_html: str):
        # 1196 rows at time of fixture capture.
        assert len(parse_book_page(book_html).chapters) == 1196

    def test_chapters_are_oldest_first(self, book_html: str):
        """The site lists newest first; the API contract is the reverse."""
        chapters = parse_book_page(book_html).chapters
        assert chapters[0].chapter == "1"
        assert chapters[0].name == "Chapter 1: Romance Dawn"
        assert chapters[-1].chapter == "1190"

    def test_decimal_chapter_numbers_survive(self, book_html: str):
        numbers = {c.chapter for c in parse_book_page(book_html).chapters}
        # One Piece has a handful of ".5"-style extras.
        assert "1053.4" in numbers
        assert "565.5" in numbers

    def test_chapters_carry_release_dates(self, book_html: str):
        chapters = parse_book_page(book_html).chapters
        assert chapters[0].released_at == "Mar-16-2019"
        assert chapters[-1].released_at == "Aug-07-2026"
        assert all(c.released_at for c in chapters)

    def test_latest_chapters_mirror_a_search_card(self, book_html: str):
        """A book page must be substitutable for a search result.

        The single-match redirect makes one out of the other, so the
        summary it produces has to carry the same newest-first preview.
        """
        title = parse_book_page(book_html).title
        assert [c.chapter for c in title.latest_chapters] == ["1190", "1189", "1188"]

    def test_a_non_book_page_is_not_found(self):
        with pytest.raises(ChapterNotFoundError):
            parse_book_page("<html><body>404</body></html>")


# ── KatanaBrowser, with the transport faked out ──────────────────────────


class _FakeResponse:
    def __init__(self, text: str, url: str, status_code: int) -> None:
        self.text = text
        self.url = url
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise OSError(f"HTTP {self.status_code}")


class _FakeSession:
    """Stands in for a ``curl_cffi`` session.

    ``redirect_to`` is how the single-result 302 is simulated: the real
    session follows it transparently and only the final ``url`` shows
    what happened, which is exactly what the browser keys off.

    GETs and POSTs are logged separately because they are two different
    site behaviours here — a page fetch and a dropdown lookup — and
    almost every assertion is about one without the other.
    """

    def __init__(
        self,
        text: str,
        *,
        redirect_to: str | None = None,
        status_code: int = 200,
        error=None,
        suggest_text: str = "",
        suggest_error=None,
    ) -> None:
        self.text = text
        self.redirect_to = redirect_to
        self.status_code = status_code
        self.error = error
        self.suggest_text = suggest_text
        self.suggest_error = suggest_error
        self.requests: list[tuple[str, dict | None]] = []
        self.posts: list[tuple[str, dict | None]] = []
        self.closed = False

    def request(
        self, method: str, url: str, params=None, data=None, headers=None, timeout=None
    ) -> _FakeResponse:
        if method == "POST":
            self.posts.append((url, data))
            if self.suggest_error is not None:
                raise self.suggest_error
            return _FakeResponse(self.suggest_text, url, self.status_code)

        self.requests.append((url, params))
        if self.error is not None:
            raise self.error
        return _FakeResponse(self.text, self.redirect_to or url, self.status_code)

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def fake_transport(monkeypatch):
    """Install one fake session behind every :class:`SessionPool`.

    Returns a setter so each test picks what the site "serves". The pool
    builds a session per thread; handing back the same object keeps the
    request log in one place.
    """
    holder: dict[str, _FakeSession] = {}

    def _serve(text: str, **kwargs) -> _FakeSession:
        sess = _FakeSession(text, **kwargs)
        holder["session"] = sess
        return sess

    monkeypatch.setattr(SessionPool, "get", lambda self: holder["session"])
    return _serve


@pytest.fixture
def make_browser():
    """Build browsers that are shut down when the test ends.

    Every one of them can start an author-lookup thread, and a leaked
    thread does not stay in its own test: it wakes later holding the
    fake session *another* test installed and logs a request there. So
    they are closed, which stops the worker before it can.

    Author lookups are off by default — ``enrich_delay_seconds=_NEVER``
    stands for "no lull will ever be long enough" — because most tests
    here are about the search path and want nothing else on the wire.
    Tests about enrichment pass a delay of 0 and get it immediately.
    """
    made: list[KatanaBrowser] = []

    def _make(**kwargs) -> KatanaBrowser:
        kwargs.setdefault("enrich_delay_seconds", _NEVER)
        made.append(KatanaBrowser(**kwargs))
        return made[-1]

    yield _make
    for b in made:
        b.close()


# Longer than any test will run, so a scheduled lookup never fires.
_NEVER = 3600.0


def _wait_until(predicate, timeout: float = 2.0) -> bool:
    """Poll ``predicate`` until it holds, or ``timeout`` passes.

    Enrichment finishes on another thread, so there is no return value to
    assert on — but there is no fixed delay to sit through either, since
    these tests run the worker with its wait set to zero. This polls the
    real contract (what a repeat search returns) and comes back the
    moment it is met, which for a passing test is a millisecond or two.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.005)
    return False


class TestBrowserSearch:
    def test_parses_a_result_list(self, make_browser, fake_transport, search_html: str):
        fake_transport(search_html)
        titles = make_browser().search("one piece")
        assert [t.slug for t in titles][:1] == ["one-piece.49"]

    def test_sends_the_name_query(self, make_browser, fake_transport, search_html: str):
        session = fake_transport(search_html)
        make_browser().search("one piece")
        url, params = session.requests[0]
        assert url == "https://mangakatana.com/"
        # m_name is the mode the site's own search bar submits.
        assert params == {"search": "one piece", "search_by": "m_name"}

    def test_a_single_match_redirects_to_a_book_page(self, make_browser, fake_transport, book_html):
        """The site 302s a one-result query straight to the series.

        Without noticing that, the search-page parser finds no cards and
        the one real match reads as "nothing found".
        """
        fake_transport(
            book_html, redirect_to="https://mangakatana.com/manga/one-piece.49"
        )
        titles = make_browser().search("one piece")
        assert [t.slug for t in titles] == ["one-piece.49"]
        assert titles[0].latest_chapters  # the preview a card would have had

    def test_repeat_queries_are_served_from_cache(self, make_browser, fake_transport, search_html):
        session = fake_transport(search_html)
        browser = make_browser()
        browser.search("one piece")
        browser.search("one piece")
        assert len(session.requests) == 1

    def test_the_cache_ignores_case_and_padding(self, make_browser, fake_transport, search_html):
        """A debounced search box sends the same query dressed differently."""
        session = fake_transport(search_html)
        browser = make_browser()
        browser.search("one piece")
        browser.search("  One Piece ")
        assert len(session.requests) == 1

    def test_an_expired_entry_is_refetched(self, make_browser, fake_transport, search_html):
        session = fake_transport(search_html)
        browser = make_browser(search_ttl_seconds=-1)
        browser.search("one piece")
        browser.search("one piece")
        assert len(session.requests) == 2

    def test_the_cache_is_bounded(self, make_browser, fake_transport, search_html):
        """Keys are user-supplied, so the cache must not grow with them."""
        session = fake_transport(search_html)
        browser = make_browser(cache_size=2)
        for query in ("a", "b", "c"):
            browser.search(query)
        browser.search("a")  # evicted by "c"
        assert len(session.requests) == 4

    def test_an_unreachable_source_is_typed(self, make_browser, fake_transport):
        fake_transport("", error=OSError("connection reset"))
        with pytest.raises(SourceUnreachableError):
            make_browser().search("one piece")


class TestEnrichSearch:
    """The author lookup itself, driven directly rather than by a thread.

    ``enrich_search`` is the whole operation; the worker only decides
    when to call it. Calling it here keeps every assertion about the
    merge exact — see :class:`TestEnrichmentScheduling` for the wiring.
    """

    def test_authors_land_in_the_cached_result(
        self, make_browser, fake_transport, search_html, suggest_html
    ):
        """The contract the reader relies on: search again, get bylines."""
        fake_transport(search_html, suggest_text=suggest_html)
        browser = make_browser()

        assert [t.author for t in browser.search("one piece")] == [""] * 5
        assert browser.enrich_search("one piece") is True
        assert [t.author for t in browser.search("one piece")] == [
            "Oda Eiichiro",
            "Boichi, Hamazaki Tatsuya, Hinata Shou",
            "Oda Eiichiro, Boichi",
            "Himegoto (ketchup)",
            "Takahashi Shin",
        ]

    def test_the_lookup_posts_the_normalised_query(
        self, make_browser, fake_transport, search_html, suggest_html
    ):
        session = fake_transport(search_html, suggest_text=suggest_html)
        browser = make_browser()
        browser.search("  One Piece ")
        browser.enrich_search("  One Piece ")

        assert session.posts == [
            ("https://mangakatana.com/", {"s": "one piece", "search_by": "m_name"})
        ]

    def test_nothing_else_about_a_title_changes(
        self, make_browser, fake_transport, search_html, suggest_html
    ):
        """Only the author moves. The rest is the search page's to say."""
        fake_transport(search_html, suggest_text=suggest_html)
        browser = make_browser()
        before = browser.search("one piece")[0]
        browser.enrich_search("one piece")
        after = browser.search("one piece")[0]

        assert after.author and not before.author
        assert (after.slug, after.name, after.status, after.cover_url) == (
            before.slug, before.name, before.status, before.cover_url,
        )
        assert after.latest_chapters == before.latest_chapters

    def test_a_title_the_dropdown_omits_keeps_its_empty_author(
        self, make_browser, fake_transport, search_html
    ):
        """The dropdown shows fewer results than the page for some queries."""
        fake_transport(
            search_html,
            suggest_text=(
                '<div class="item">'
                '<a href="https://mangakatana.com/manga/one-piece.49" class="title">a</a>'
                '<div class="authors"><a class="author" href="#">Oda Eiichiro</a></div>'
                "</div>"
            ),
        )
        browser = make_browser()
        browser.search("one piece")
        assert browser.enrich_search("one piece") is True

        authors = [t.author for t in browser.search("one piece")]
        assert authors[0] == "Oda Eiichiro"
        assert authors[1:] == [""] * 4

    def test_a_throttled_lookup_leaves_the_entry_alone(
        self, make_browser, fake_transport, search_html
    ):
        """The likeliest failure, and it must cost nothing."""
        fake_transport(search_html, suggest_text="")
        browser = make_browser()
        browser.search("one piece")

        assert browser.enrich_search("one piece") is False
        assert [t.author for t in browser.search("one piece")] == [""] * 5

    def test_an_unreachable_lookup_does_not_raise(
        self, make_browser, fake_transport, search_html
    ):
        """It runs on a worker thread; raising would only kill that."""
        fake_transport(
            search_html, suggest_error=OSError("connection reset")
        )
        browser = make_browser()
        browser.search("one piece")

        assert browser.enrich_search("one piece") is False
        assert [t.author for t in browser.search("one piece")] == [""] * 5

    def test_unparseable_credits_leave_the_entry_alone(
        self, make_browser, fake_transport, search_html
    ):
        fake_transport(search_html, suggest_text="<html><p>nope</p></html>")
        browser = make_browser()
        browser.search("one piece")

        assert browser.enrich_search("one piece") is False
        assert [t.author for t in browser.search("one piece")] == [""] * 5

    def test_an_unsearched_query_costs_no_request(
        self, make_browser, fake_transport, search_html, suggest_html
    ):
        """Nothing is cached, so there is nothing the answer could fill."""
        session = fake_transport(search_html, suggest_text=suggest_html)

        assert make_browser().enrich_search("one piece") is False
        assert session.posts == []

    def test_an_expired_entry_is_not_looked_up(
        self, make_browser, fake_transport, search_html, suggest_html
    ):
        """A lookup that comes back after the TTL has nowhere to land."""
        session = fake_transport(search_html, suggest_text=suggest_html)
        browser = make_browser(search_ttl_seconds=-1)
        browser.search("one piece")

        assert browser.enrich_search("one piece") is False
        assert session.posts == []


class TestEnrichmentScheduling:
    """That a search actually starts the lookup, and which search wins.

    Mostly run with the wait set to zero, so the worker fires as soon as
    it is handed something and these finish in milliseconds. The one
    test about *choosing* between two queries needs them both scheduled
    before the worker moves, so it uses a short wait instead.
    """

    def test_a_search_enriches_itself_in_the_background(
        self, make_browser, fake_transport, search_html, suggest_html
    ):
        fake_transport(search_html, suggest_text=suggest_html)
        browser = make_browser(enrich_delay_seconds=0)

        # The search itself must not wait for any of this.
        assert [t.author for t in browser.search("one piece")] == [""] * 5
        assert _wait_until(
            lambda: browser.search("one piece")[0].author == "Oda Eiichiro"
        )

    def test_a_single_match_needs_no_lookup(
        self, make_browser, fake_transport, book_html, suggest_html
    ):
        """The redirect parsed a book page, which credits its author."""
        session = fake_transport(
            book_html,
            redirect_to="https://mangakatana.com/manga/one-piece.49",
            suggest_text=suggest_html,
        )
        browser = make_browser(enrich_delay_seconds=0)

        assert browser.search("one piece")[0].author == "Oda Eiichiro"
        assert not _wait_until(lambda: session.posts, timeout=0.3)

    def test_a_no_match_search_looks_nothing_up(
        self, make_browser, fake_transport, suggest_html
    ):
        """No cards, no slugs, nothing a dropdown could be joined to."""
        session = fake_transport(
            "<html><body><div id='book_list'></div></body></html>",
            suggest_text=suggest_html,
        )
        browser = make_browser(enrich_delay_seconds=0)

        assert browser.search("zzzz") == []
        assert not _wait_until(lambda: session.posts, timeout=0.3)

    def test_a_cached_search_does_not_look_up_again(
        self, make_browser, fake_transport, search_html, suggest_html
    ):
        """Repeat queries are the common case; each must not re-POST."""
        session = fake_transport(search_html, suggest_text=suggest_html)
        browser = make_browser(enrich_delay_seconds=0)

        browser.search("one piece")
        assert _wait_until(lambda: len(session.posts) == 1)
        for _ in range(3):
            browser.search("one piece")
        assert not _wait_until(lambda: len(session.posts) > 1, timeout=0.3)

    def test_the_newest_query_wins(self, make_browser, fake_transport, suggest_html):
        """Typing is a burst of searches, and only the last is on screen.

        The bug this pins down: queued in order, the prefixes each spend
        a lull before the real query gets one, and the client — which
        asks twice and then stops — has given up long before its turn
        comes. So a prefix is dropped rather than looked up, and never
        reaches the wire at all.
        """
        session = fake_transport(
            _search_page("one-punch-man.5"), suggest_text=suggest_html
        )
        # Long enough that every search is in before the worker's first
        # lull — these are dictionary work against a fake transport —
        # and short enough that the test does not sit on it.
        browser = make_browser(enrich_delay_seconds=0.1)

        for query in ("one", "onep", "onepu", "onepunch"):
            browser.search(query)

        assert _wait_until(lambda: session.posts, timeout=3.0)
        assert [data["s"] for _, data in session.posts] == ["onepunch"]
        # And the prefixes are gone, not merely behind it.
        assert not _wait_until(lambda: len(session.posts) > 1, timeout=0.5)


class TestAuthorMemo:
    """Credits already paid for, reused instead of re-fetched.

    The dropdown is capped at five results per query and no other list
    view on the site names an author, so the only way past that ceiling
    is to stop discarding what we have already read. These are about
    that: what teaches the memo, what it teaches back, and its bound.
    """

    def test_a_book_page_credits_later_searches(
        self, make_browser, fake_transport, book_html
    ):
        """Opening a series is the memo's best source — readers do it."""
        fake_transport(book_html)
        browser = make_browser()
        browser.title_detail("one-piece.49")

        session = fake_transport(_search_page("one-piece.49", "unknown.2"))
        titles = browser.search("one piece")

        assert titles[0].author == "Oda Eiichiro"
        assert titles[1].author == ""  # never seen, nothing to recall
        assert session.posts == []  # and no lookup was needed for the first

    def test_the_dropdown_credits_later_searches(
        self, make_browser, fake_transport, search_html, suggest_html
    ):
        """Five credits fetched for one query are worth more than one."""
        fake_transport(search_html, suggest_text=suggest_html)
        browser = make_browser()
        browser.search("one piece")
        browser.enrich_search("one piece")

        session = fake_transport(_search_page("kimi-no-kakera.15363"))
        assert browser.search("kimi")[0].author == "Takahashi Shin"
        assert session.posts == []

    def test_the_memo_fills_what_the_dropdown_left_out(
        self, make_browser, fake_transport, suggest_html
    ):
        """The whole point: past five, the memo is the only source left.

        ``x.1`` is deliberately a series the dropdown says nothing about,
        so the credit it ends up with can only have come from the memo.
        """
        fake_transport(_book_page('<a class="author" href="#">Drew X</a>'))
        browser = make_browser()
        browser.title_detail("x.1")

        # A query running past the five results one dropdown can credit.
        beyond = [f"other-{i}.{i}" for i in range(20)]
        fake_transport(
            _search_page("x.1", "one-piece.49", *beyond), suggest_text=suggest_html
        )
        browser.search("teacher")
        assert browser.enrich_search("teacher") is True

        credited = {t.slug: t.author for t in browser.search("teacher")}
        assert credited["x.1"] == "Drew X"  # memo only
        assert credited["one-piece.49"] == "Oda Eiichiro"  # dropdown
        assert credited["other-0.0"] == ""  # neither knows it

    def test_the_dropdown_beats_the_memo(
        self, make_browser, fake_transport, suggest_html
    ):
        """The answer to *this* query outranks a memory of an older one."""
        fake_transport(
            _book_page('<a class="author" href="#">Stale Name</a>', slug="one-piece.49")
        )
        browser = make_browser()
        browser.title_detail("one-piece.49")

        fake_transport(_search_page("one-piece.49"), suggest_text=suggest_html)
        assert browser.search("one piece")[0].author == "Stale Name"
        browser.enrich_search("one piece")
        assert browser.search("one piece")[0].author == "Oda Eiichiro"

    def test_a_fully_credited_result_needs_no_lookup(
        self, make_browser, fake_transport, book_html
    ):
        """Nothing left to fill means nothing worth a request."""
        fake_transport(book_html)
        browser = make_browser(enrich_delay_seconds=0)
        browser.title_detail("one-piece.49")

        session = fake_transport(_search_page("one-piece.49"))
        assert browser.search("one piece")[0].author == "Oda Eiichiro"
        assert not _wait_until(lambda: session.posts, timeout=0.3)

    def test_an_uncredited_series_is_not_remembered(
        self, make_browser, fake_transport
    ):
        """A blank is not knowledge, and must not evict something real."""
        fake_transport(_book_page(""))
        browser = make_browser(author_memo_size=1)
        browser.title_detail("x.1")

        fake_transport(_search_page("x.1"))
        assert browser.search("x")[0].author == ""

    def test_the_memo_is_bounded(self, make_browser, fake_transport):
        """Per-process memory, so it cannot grow with what people open."""
        browser = make_browser(author_memo_size=2)
        for slug in ("a.1", "b.2", "c.3"):
            fake_transport(
                _book_page(f'<a class="author" href="#">Drew {slug}</a>', slug=slug)
            )
            browser.title_detail(slug)

        fake_transport(_search_page("a.1", "b.2", "c.3"))
        credited = {t.slug: t.author for t in browser.search("abc")}

        assert credited["a.1"] == ""  # oldest, evicted by "c.3"
        assert credited["b.2"] == "Drew b.2"
        assert credited["c.3"] == "Drew c.3"


class TestBrowserTitleDetail:
    def test_fetches_the_book_page(self, make_browser, fake_transport, book_html: str):
        session = fake_transport(book_html)
        detail = make_browser().title_detail("one-piece.49")
        assert session.requests[0][0] == "https://mangakatana.com/manga/one-piece.49"
        assert detail.title.name == "One Piece"
        assert len(detail.chapters) == 1196

    def test_repeat_lookups_are_served_from_cache(self, make_browser, fake_transport, book_html):
        session = fake_transport(book_html)
        browser = make_browser()
        browser.title_detail("one-piece.49")
        browser.title_detail("one-piece.49")
        assert len(session.requests) == 1

    def test_an_unknown_series_is_not_found(self, make_browser, fake_transport):
        """The site really does 404 an id it has never issued.

        Typed apart from an outage on purpose: a 503 would tell the user
        to retry a slug that will never resolve.
        """
        fake_transport("<html><body>404</body></html>", status_code=404)
        with pytest.raises(ChapterNotFoundError):
            make_browser().title_detail("no-such-series.99999999")

    def test_a_page_that_is_not_a_book_is_not_found(self, make_browser, fake_transport):
        fake_transport("<html><body>nope</body></html>")
        with pytest.raises(ChapterNotFoundError):
            make_browser().title_detail("no-such-series.1")

    def test_a_server_error_is_an_outage(self, make_browser, fake_transport):
        fake_transport("", status_code=503)
        with pytest.raises(SourceUnreachableError):
            make_browser().title_detail("one-piece.49")

    def test_an_unreachable_source_is_typed(self, make_browser, fake_transport):
        fake_transport("", error=OSError("dns failure"))
        with pytest.raises(SourceUnreachableError):
            make_browser().title_detail("one-piece.49")

    def test_the_slug_is_taken_from_the_page_not_the_request(
        self, make_browser, fake_transport, book_html: str
    ):
        """The site resolves a slug on its id alone, ignoring the name.

        ``anything-at-all.49`` serves One Piece. The result has to carry
        the slug the page claims, or a client that stores it keeps a
        guess instead of the real identifier.
        """
        fake_transport(book_html)
        detail = make_browser().title_detail("anything-at-all.49")
        assert detail.title.slug == "one-piece.49"
