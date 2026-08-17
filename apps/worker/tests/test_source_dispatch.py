"""A job's URL decides which connector downloads it.

The API accepts chapter URLs from both sources — MangaPlus viewer URLs
from browsing, MangaKatana URLs from browsing or a paste — so the worker
has to route them. It used to call MangaPlus unconditionally, which meant
every MangaKatana URL the API happily accepted died here with an
``invalid_url`` it could never satisfy.

Dispatch is on the connectors' own URL parsers rather than a host table
kept in this module, so these tests use real URLs: a table would pass
against itself while disagreeing with what the connectors accept.
"""

from __future__ import annotations

import pytest
from svr_worker.pipeline import _downloader_for

from svr.download import base as source
from svr.download import mangakatana, mangaplus

_MANGAPLUS_URL = "https://mangaplus.shueisha.co.jp/viewer/1000486"
_KATANA_URL = "https://mangakatana.com/manga/boku-no-hero-academia.551/c1"


class TestDownloaderFor:
    def test_a_viewer_url_goes_to_mangaplus(self):
        assert _downloader_for(_MANGAPLUS_URL) is mangaplus.download_chapter

    def test_a_katana_url_goes_to_mangakatana(self):
        assert _downloader_for(_KATANA_URL) is mangakatana.download_chapter

    def test_a_browsed_katana_chapter_url_is_routed(self):
        """The exact shape GET /titles/katana/{slug}/chapters hands out."""
        assert (
            _downloader_for("https://mangakatana.com/manga/one-piece.49/c1053.4")
            is mangakatana.download_chapter
        )

    @pytest.mark.parametrize(
        "url",
        [
            "https://example.com/manga/x.1/c1",
            "not a url",
            "https://mangakatana.com/manga/x.1",  # a series, not a chapter
        ],
    )
    def test_an_unroutable_url_is_rejected_by_the_connector(self, url: str):
        """The rejection has to come from a connector, not from dispatch.

        Whichever downloader a stray URL lands on must refuse it with
        ``InvalidUrlError``, which is what ``run_job`` maps to the
        ``invalid_url`` error code. Dispatch itself never decides a URL
        is bad — it only picks who gets to say so.
        """
        downloader = _downloader_for(url)
        with pytest.raises(source.InvalidUrlError):
            downloader(url, tmp_out := None)  # noqa: F841 — never reached

    def test_the_two_connectors_take_the_same_arguments(self):
        """Dispatch returns one of two functions the caller calls blindly."""
        import inspect

        katana = inspect.signature(mangakatana.download_chapter).parameters
        plus = inspect.signature(mangaplus.download_chapter).parameters
        required = {"url", "out_dir", "delay", "overwrite", "concurrency",
                    "on_progress"}
        assert required <= set(katana)
        assert required <= set(plus)
