"""Tests for the MangaKatana connector's pure (offline) helpers.

Network-hitting code paths (``download_chapter``) are exercised end-to-end
by the API integration tests; the parser needs to be verified against the
real page HTML which we've frozen as a fixture.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from svr.download.mangakatana import (
    ChapterNotFoundError,
    InvalidUrlError,
    extract_meta,
    extract_page_urls,
    parse_chapter_url,
)

_FIXTURE = Path(__file__).parent / "fixtures" / "mangakatana_c1.html"


@pytest.fixture(scope="module")
def chapter_html() -> str:
    return _FIXTURE.read_text()


class TestParseChapterUrl:
    def test_valid_reference_url(self):
        slug, chapter = parse_chapter_url(
            "https://mangakatana.com/manga/boku-no-hero-academia.551/c1"
        )
        assert slug == "boku-no-hero-academia.551"
        assert chapter == "1"

    def test_decimal_chapter(self):
        _, chapter = parse_chapter_url(
            "https://mangakatana.com/manga/some-series.1/c12.5"
        )
        assert chapter == "12.5"

    def test_version_suffix(self):
        _, chapter = parse_chapter_url(
            "https://mangakatana.com/manga/some-series.1/c3v2"
        )
        assert chapter == "3v2"

    def test_trailing_slash_ok(self):
        parse_chapter_url("https://mangakatana.com/manga/x.1/c1/")

    def test_www_host_ok(self):
        parse_chapter_url("https://www.mangakatana.com/manga/x.1/c1")

    def test_upper_case_scheme_ok(self):
        # urlparse lowercases scheme automatically
        parse_chapter_url("HTTPS://mangakatana.com/manga/x.1/c1")

    @pytest.mark.parametrize(
        "url",
        [
            "not a url",
            "ftp://mangakatana.com/manga/x/c1",
            "https://example.com/manga/x.1/c1",
            "https://mangakatana.com/",
            "https://mangakatana.com/manga/x.1",  # missing chapter segment
            "https://mangakatana.com/manga/x.1/chapter-1",  # wrong prefix
            "https://mangakatana.com/manga/x.1/c",  # empty chapter number
        ],
    )
    def test_invalid_urls(self, url: str):
        with pytest.raises(InvalidUrlError):
            parse_chapter_url(url)


class TestExtractPageUrls:
    def test_reference_chapter_has_expected_count(self, chapter_html: str):
        urls = extract_page_urls(chapter_html)
        # BnHA ch.1 has 52 pages at time of fixture capture.
        assert len(urls) == 52

    def test_urls_are_cdn_hosted(self, chapter_html: str):
        urls = extract_page_urls(chapter_html)
        assert all("mangakatana.com" in u for u in urls)
        assert all(u.rsplit(".", 1)[-1].lower() in {"jpg", "jpeg", "webp", "png"} for u in urls)

    def test_urls_are_ordered(self, chapter_html: str):
        # Filenames end with /{index}.jpg — verify strictly increasing.
        urls = extract_page_urls(chapter_html)
        indices = [int(u.rsplit("/", 1)[-1].split(".")[0]) for u in urls]
        assert indices == sorted(indices)
        assert indices[0] == 0
        assert indices[-1] == len(urls) - 1

    def test_empty_html_returns_empty(self):
        assert extract_page_urls("<html></html>") == []

    def test_prefers_thzq_over_other_arrays(self):
        # Even if a rival array appears first with fewer entries, thzq wins.
        html = """
        <script>
          var ytaw = ['https://i1.mangakatana.com/token/a/0.jpg'];
          var thzq = [
            'https://i1.mangakatana.com/token/x/0.jpg',
            'https://i1.mangakatana.com/token/y/1.jpg'
          ];
        </script>
        """
        urls = extract_page_urls(html)
        assert len(urls) == 2
        assert urls[0].endswith("/x/0.jpg")


class TestExtractMeta:
    def test_reference_chapter_meta(self, chapter_html: str):
        meta = extract_meta(chapter_html, slug="boku-no-hero-academia.551",
                            chapter="1", page_count=52)
        assert meta.series == "Boku no Hero Academia"
        assert meta.chapter == "1"
        assert meta.title == "Midoriya Izuku: The Origin"
        assert meta.page_count == 52

    def test_falls_back_to_slug_when_title_missing(self):
        meta = extract_meta("<html></html>", slug="my-series.99",
                            chapter="3", page_count=10)
        assert meta.series == "my-series.99"
        assert meta.chapter == "3"
        assert meta.title is None
        assert meta.page_count == 10

    def test_falls_back_when_title_shape_unknown(self):
        html = "<title>Some random string</title>"
        meta = extract_meta(html, slug="fallback.1", chapter="2", page_count=5)
        assert meta.series == "fallback.1"
        assert meta.title is None
