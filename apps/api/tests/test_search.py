"""GET /search and GET /titles/{titleId}/chapters.

The catalogue and API client on ``app.state`` are replaced with stubs —
these tests are about the routes' contract (shape, status codes, rate
limiting, error mapping), not about MangaPlus being reachable. Decoding
the real wire format is covered in ``tests/test_mangaplus.py`` against
frozen fixtures.
"""

from __future__ import annotations

import pytest

from svr.download.base import ChapterNotFoundError, SourceUnreachableError
from svr.download.mangaplus.client import ChapterRef, TitleDetail, TitleRef


def _title(title_id=100020, name="One Piece", language="eng"):
    return TitleRef(title_id, name, "Eiichiro Oda", language, "https://img/1.webp")


def _chapter(chapter_id=1000486, name="#001", locked=False):
    return ChapterRef(
        chapter_id=chapter_id,
        title_id=100020,
        name=name,
        sub_title="Romance Dawn",
        thumbnail_url="https://img/thumb.webp",
        start_timestamp=1547996400,
        end_timestamp=2145884400,
        locked=locked,
    )


class _StubCatalogue:
    def __init__(self, titles=None, error=None):
        self.titles = titles if titles is not None else [_title()]
        self.error = error
        self.calls = []

    def search(self, query, *, language="eng", limit=40):
        self.calls.append((query, language, limit))
        if self.error:
            raise self.error
        return self.titles[:limit]


class _StubClient:
    def __init__(self, detail=None, error=None):
        self.detail = detail
        self.error = error
        self.closed = False

    def title_detail(self, title_id):
        if self.error:
            raise self.error
        return self.detail

    def close(self) -> None:
        # Shutdown closes the client it owns; the stub stands in for that.
        self.closed = True


@pytest.fixture
def stubbed(api_client):
    """Install stub catalogue + client; hand back both for assertions."""
    catalogue = _StubCatalogue()
    client = _StubClient(
        detail=TitleDetail(
            title=_title(),
            overview="Pirates.",
            chapters=[_chapter(), _chapter(1000487, "#002")],
            region_code="IT",
            viewing_period_description="The latest 3 chapters are viewable.",
        )
    )
    api_client.app.state.catalogue = catalogue
    api_client.app.state.mangaplus = client
    return api_client, catalogue, client


class TestSearch:
    def test_returns_matching_titles(self, stubbed):
        client, _, _ = stubbed
        r = client.get("/search", params={"q": "one piece"})
        assert r.status_code == 200
        body = r.json()
        assert body["query"] == "one piece"
        assert body["titles"][0]["title_id"] == 100020
        assert body["titles"][0]["name"] == "One Piece"
        assert body["titles"][0]["language"] == "eng"

    def test_passes_configured_language_and_limit(self, stubbed):
        client, catalogue, _ = stubbed
        client.get("/search", params={"q": "x"})
        _, language, limit = catalogue.calls[0]
        assert language == "eng"
        assert limit == 40

    def test_empty_query_is_rejected(self, stubbed):
        client, _, _ = stubbed
        assert client.get("/search", params={"q": ""}).status_code == 422

    def test_missing_query_is_rejected(self, stubbed):
        client, _, _ = stubbed
        assert client.get("/search").status_code == 422

    def test_overlong_query_is_rejected(self, stubbed):
        client, _, _ = stubbed
        assert client.get("/search", params={"q": "x" * 200}).status_code == 422

    def test_no_matches_is_an_empty_list_not_a_404(self, stubbed):
        client, catalogue, _ = stubbed
        catalogue.titles = []
        r = client.get("/search", params={"q": "nothing"})
        assert r.status_code == 200
        assert r.json()["titles"] == []

    def test_cold_catalogue_returns_503_with_retry_after(self, stubbed):
        client, catalogue, _ = stubbed
        catalogue.error = SourceUnreachableError("down")
        r = client.get("/search", params={"q": "one"})
        assert r.status_code == 503
        assert r.json()["detail"]["code"] == "source_unreachable"
        assert "Retry-After" in r.headers


class TestMergedSearch:
    """Search spans the local catalog and upstream, catalog first."""

    def _seed_index(self, client, entries):
        from svr_api import catalog

        catalog.write_index(client.app.state.storage, entries)
        # The route reads through a TTL cache; rebuild it so the test's
        # freshly-written index is what gets searched.
        client.app.state.catalog_index = catalog.CatalogIndex(
            client.app.state.storage, ttl_seconds=60.0
        )

    def test_catalogued_titles_come_first(self, stubbed):
        client, catalogue, _ = stubbed
        catalogue.titles = [_title(200, "One Piece Party")]
        self._seed_index(client, [
            {"title_id": 100020, "name": "One Piece", "author": "Oda",
             "portrait_image_url": None, "chapter_count": 1190,
             "archived_count": 1190, "status": "ongoing"},
        ])
        titles = client.get("/search", params={"q": "one piece"}).json()["titles"]

        assert [t["title_id"] for t in titles] == [100020, 200]

    def test_a_catalogued_title_is_not_duplicated_by_upstream(self, stubbed):
        client, catalogue, _ = stubbed
        catalogue.titles = [_title(100020, "One Piece")]  # same id upstream
        self._seed_index(client, [
            {"title_id": 100020, "name": "One Piece", "author": "Oda",
             "portrait_image_url": None, "chapter_count": 1190,
             "archived_count": 1190, "status": "ongoing"},
        ])
        titles = client.get("/search", params={"q": "one piece"}).json()["titles"]
        assert [t["title_id"] for t in titles] == [100020]

    def test_upstream_only_titles_still_appear(self, stubbed):
        client, _, _ = stubbed
        self._seed_index(client, [])
        titles = client.get("/search", params={"q": "one piece"}).json()["titles"]
        assert [t["title_id"] for t in titles] == [100020]

    def test_catalog_survives_an_upstream_outage(self, stubbed):
        """The point of a local catalog: it works when the source doesn't."""
        client, catalogue, _ = stubbed
        catalogue.error = SourceUnreachableError("mangaplus down")
        self._seed_index(client, [
            {"title_id": 100020, "name": "One Piece", "author": "Oda",
             "portrait_image_url": None, "chapter_count": 1190,
             "archived_count": 1190, "status": "ongoing"},
        ])
        r = client.get("/search", params={"q": "one piece"})
        assert r.status_code == 200
        assert [t["title_id"] for t in r.json()["titles"]] == [100020]

    def test_upstream_outage_with_no_catalog_match_is_503(self, stubbed):
        client, catalogue, _ = stubbed
        catalogue.error = SourceUnreachableError("mangaplus down")
        self._seed_index(client, [])
        r = client.get("/search", params={"q": "one piece"})
        assert r.status_code == 503
        assert "Retry-After" in r.headers

    def test_total_results_respect_the_limit(self, stubbed):
        client, catalogue, _ = stubbed
        catalogue.titles = [_title(900 + i, f"Match {i}") for i in range(40)]
        self._seed_index(client, [
            {"title_id": i, "name": f"Match cat {i}", "author": "",
             "portrait_image_url": None, "chapter_count": 1, "archived_count": 1,
             "status": "completed"}
            for i in range(30)
        ])
        titles = client.get("/search", params={"q": "match"}).json()["titles"]
        assert len(titles) <= 40  # settings.search_limit


class TestCatalog:
    """The pre-built catalog is preferred over a live source call."""

    def _seed(self, client, chapters):
        """Write a catalog title record into the app's storage."""
        from svr_api import catalog

        storage = client.app.state.storage
        record = {
            "title_id": 100034,
            "name": "Jujutsu Kaisen",
            "author": "Gege Akutami",
            "language": "eng",
            "portrait_image_url": "https://img/jjk.webp",
            "overview": "Curses.",
            "region_code": "IT",
            "chapters": chapters,
        }
        catalog.write_title(storage, record)
        catalog.write_index(storage, [{
            "title_id": 100034, "name": "Jujutsu Kaisen", "author": "Gege Akutami",
            "portrait_image_url": "https://img/jjk.webp",
            "chapter_count": len(chapters), "archived_count":
                sum(c["archived"] for c in chapters),
        }])

    def test_index_lists_held_series(self, stubbed):
        client, _, _ = stubbed
        self._seed(client, [
            {"chapter_id": 1, "name": "#001", "chapter": "1", "archived": True},
        ])
        body = client.get("/catalog").json()
        assert body["titles"][0]["name"] == "Jujutsu Kaisen"
        assert body["titles"][0]["archived_count"] == 1

    def test_empty_index_is_empty_list(self, stubbed):
        client, _, _ = stubbed
        assert client.get("/catalog").json() == {"titles": []}

    def test_chapters_served_from_catalog_without_a_source_call(self, stubbed):
        client, _, api = stubbed
        api.error = ChapterNotFoundError("source must not be called")  # would 404
        self._seed(client, [
            {"chapter_id": 1001292, "name": "#045", "chapter": "45",
             "sub_title": "Sage", "archived": True},
            {"chapter_id": 1001293, "name": "#046", "chapter": "46",
             "sub_title": None, "archived": False},
        ])
        body = client.get("/titles/100034/chapters").json()

        assert body["from_catalog"] is True
        assert [c["archived"] for c in body["chapters"]] == [True, False]
        first = body["chapters"][0]
        assert first["locked"] is False
        assert first["viewer_url"] == "https://mangaplus.shueisha.co.jp/viewer/1001292"

    def test_uncatalogued_title_still_hits_the_source(self, stubbed):
        client, _, _ = stubbed  # nothing seeded
        body = client.get("/titles/100020/chapters").json()
        assert body["from_catalog"] is False
        assert body["title"]["name"] == "One Piece"


class TestListChapters:
    def test_lists_chapters_with_submittable_urls(self, stubbed):
        client, _, _ = stubbed
        r = client.get("/titles/100020/chapters")
        assert r.status_code == 200
        body = r.json()

        assert body["title"]["name"] == "One Piece"
        assert body["region_code"] == "IT"
        assert len(body["chapters"]) == 2

        first = body["chapters"][0]
        assert first["chapter_id"] == 1000486
        assert first["name"] == "#001"
        assert first["chapter"] == "1"  # normalized for display
        assert first["sub_title"] == "Romance Dawn"
        assert (
            first["viewer_url"]
            == "https://mangaplus.shueisha.co.jp/viewer/1000486"
        )

    def test_viewer_url_is_accepted_by_post_chapters(self, stubbed):
        """The two endpoints have to agree, or browsing goes nowhere."""
        client, _, _ = stubbed
        url = client.get("/titles/100020/chapters").json()["chapters"][0]["viewer_url"]
        r = client.post("/chapters", json={"url": url})
        assert r.status_code == 202

    def test_locked_chapters_are_flagged(self, stubbed):
        """The reader needs this to disable a chapter it cannot fetch."""
        client, _, api = stubbed
        api.detail = TitleDetail(
            title=_title(),
            overview=None,
            chapters=[_chapter(1, "#001"), _chapter(2, "#045", locked=True)],
            region_code="IT",
            viewing_period_description=None,
        )
        chapters = client.get("/titles/100020/chapters").json()["chapters"]
        assert [c["locked"] for c in chapters] == [False, True]

    def test_unknown_title_is_404(self, stubbed):
        client, _, api = stubbed
        api.error = ChapterNotFoundError("no such title")
        r = client.get("/titles/999/chapters")
        assert r.status_code == 404
        assert r.json()["detail"]["code"] == "chapter_not_found"

    def test_non_numeric_title_id_is_rejected(self, stubbed):
        client, _, _ = stubbed
        assert client.get("/titles/abc/chapters").status_code == 422


class TestRateLimiting:
    def test_browse_endpoints_share_one_budget(self, stubbed, monkeypatch):
        client, _, _ = stubbed
        from svr_api.ratelimit import RateLimiter

        client.app.state.search_limiter = RateLimiter(capacity=2, per_seconds=60)

        assert client.get("/search", params={"q": "a"}).status_code == 200
        assert client.get("/titles/100020/chapters").status_code == 200
        # Third call exhausts the shared bucket regardless of endpoint.
        r = client.get("/search", params={"q": "b"})
        assert r.status_code == 429
        assert r.json()["detail"]["code"] == "rate_limited"
        assert "Retry-After" in r.headers
