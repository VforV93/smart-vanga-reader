"""Tests for the MangaKatana connector's pure (offline) helpers.

The parser is verified against the real page HTML, which we've frozen as
a fixture. ``download_chapter`` is driven here too, with the transport
faked out: the orchestration around the fetch — concurrency, ordering,
progress accounting, pacing — is ours and worth pinning, even though the
HTTP itself belongs to the API integration tests.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import pytest

from svr.download import fetch
from svr.download.base import DownloadFailedError
from svr.download.fetch import RequestGate
from svr.download.mangakatana import (
    InvalidUrlError,
    download_chapter,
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


# ── download_chapter, with the transport faked out ───────────────────────

_URL = "https://mangakatana.com/manga/boku-no-hero-academia.551/c1"


class _FakeResponse:
    def __init__(self, text: str) -> None:
        self.text = text

    def raise_for_status(self) -> None:
        pass


class _FakeSession:
    """Stands in for a ``curl_cffi`` session — chapter HTML only.

    Page fetches never reach a session here; ``download_image`` is faked
    separately so tests can control timing and failure per page.
    """

    def __init__(self, html: str, referer: str) -> None:
        self._html = html
        self.referer = referer
        self.closed = False

    def get(self, url: str, timeout: float | None = None) -> _FakeResponse:
        return _FakeResponse(self._html)

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def fake_sessions(monkeypatch, chapter_html: str) -> list[_FakeSession]:
    """Replace session construction; hand back every session created."""
    made: list[_FakeSession] = []

    def _build(headers: dict[str, str], impersonate: str | None = None) -> _FakeSession:
        sess = _FakeSession(chapter_html, headers["Referer"])
        made.append(sess)
        return sess

    monkeypatch.setattr(fetch, "new_session", _build)
    return made


def _fake_pages(monkeypatch, *, hook=None) -> None:
    """Make each page fetch write a one-byte file instead of doing IO."""

    def _download_image(sess, url: str, out_dir: Path, stem: str) -> Path:
        if hook is not None:
            hook(url, stem)
        dest = out_dir / f"{stem}.jpg"
        dest.write_bytes(b"x")
        return dest

    monkeypatch.setattr(fetch, "download_image", _download_image)


class TestDownloadChapter:
    def test_writes_every_page_and_orders_the_manifest(
        self, monkeypatch, tmp_path: Path, fake_sessions
    ):
        _fake_pages(monkeypatch)
        meta = download_chapter(_URL, tmp_path, delay=0, concurrency=6)

        assert meta.page_count == 52
        assert len(sorted(tmp_path.glob("*.jpg"))) == 52

        manifest = json.loads((tmp_path / "manifest.json").read_text())
        assert manifest["count"] == 52
        # Concurrency must not leak into the recorded page order.
        assert [p["index"] for p in manifest["pages"]] == list(range(1, 53))

    def test_completion_order_does_not_reorder_the_manifest(
        self, monkeypatch, tmp_path: Path, fake_sessions
    ):
        # Later pages finish first, so any code that appended in
        # completion order would produce a reversed manifest.
        def _hook(url: str, stem: str) -> None:
            time.sleep((60 - int(stem)) / 2000)

        _fake_pages(monkeypatch, hook=_hook)
        download_chapter(_URL, tmp_path, delay=0, concurrency=8)

        manifest = json.loads((tmp_path / "manifest.json").read_text())
        assert [p["index"] for p in manifest["pages"]] == list(range(1, 53))

    def test_progress_counts_completions_monotonically(
        self, monkeypatch, tmp_path: Path, fake_sessions
    ):
        seen: list[int] = []
        lock = threading.Lock()

        def _on_progress(done: int, total: int) -> None:
            assert total == 52
            with lock:
                seen.append(done)

        _fake_pages(monkeypatch)
        download_chapter(
            _URL, tmp_path, delay=0, concurrency=6, on_progress=_on_progress
        )

        # One report per page, and the counter is a completion count —
        # so the multiset is exactly 1..52 regardless of finish order.
        assert sorted(seen) == list(range(1, 53))

    def test_fetches_actually_overlap(self, monkeypatch, tmp_path: Path, fake_sessions):
        live = 0
        peak = 0
        lock = threading.Lock()

        def _hook(url: str, stem: str) -> None:
            nonlocal live, peak
            with lock:
                live += 1
                peak = max(peak, live)
            time.sleep(0.02)
            with lock:
                live -= 1

        _fake_pages(monkeypatch, hook=_hook)
        download_chapter(_URL, tmp_path, delay=0, concurrency=4)

        # The point of the change: more than one fetch in flight. Asserting
        # ">1" rather than "==4" keeps this from being a scheduler race.
        assert peak > 1

    def test_concurrency_one_is_serial(self, monkeypatch, tmp_path: Path, fake_sessions):
        live = 0
        peak = 0
        lock = threading.Lock()

        def _hook(url: str, stem: str) -> None:
            nonlocal live, peak
            with lock:
                live += 1
                peak = max(peak, live)
            with lock:
                live -= 1

        _fake_pages(monkeypatch, hook=_hook)
        download_chapter(_URL, tmp_path, delay=0, concurrency=1)

        assert peak == 1
        assert len(sorted(tmp_path.glob("*.jpg"))) == 52

    def test_page_failure_names_the_page(
        self, monkeypatch, tmp_path: Path, fake_sessions
    ):
        def _hook(url: str, stem: str) -> None:
            if int(stem) == 7:
                raise OSError("connection reset")

        _fake_pages(monkeypatch, hook=_hook)
        with pytest.raises(DownloadFailedError, match=r"page 7/52"):
            download_chapter(_URL, tmp_path, delay=0, concurrency=6)

    def test_existing_pages_are_skipped(
        self, monkeypatch, tmp_path: Path, fake_sessions
    ):
        (tmp_path / "003.jpg").write_bytes(b"already here")
        fetched: list[str] = []

        def _hook(url: str, stem: str) -> None:
            fetched.append(stem)

        _fake_pages(monkeypatch, hook=_hook)
        download_chapter(_URL, tmp_path, delay=0, concurrency=6)

        assert "003" not in fetched
        assert len(fetched) == 51
        assert (tmp_path / "003.jpg").read_bytes() == b"already here"

        manifest = json.loads((tmp_path / "manifest.json").read_text())
        skipped = [p for p in manifest["pages"] if p.get("skipped")]
        assert [p["index"] for p in skipped] == [3]

    def test_sessions_are_closed(self, monkeypatch, tmp_path: Path, fake_sessions):
        _fake_pages(monkeypatch)
        download_chapter(_URL, tmp_path, delay=0, concurrency=4)

        # A worker runs for weeks; a chapter must not leak libcurl handles.
        assert fake_sessions
        assert all(s.closed for s in fake_sessions)

    def test_sessions_carry_this_chapters_referer(
        self, monkeypatch, tmp_path: Path, fake_sessions
    ):
        _fake_pages(monkeypatch)
        download_chapter(_URL, tmp_path, delay=0, concurrency=4)

        assert all(s.referer == _URL for s in fake_sessions)


class TestRequestGate:
    def test_spaces_request_starts(self):
        gate = RequestGate(0.02)
        start = time.monotonic()
        for _ in range(4):
            gate.wait_turn()
        # First goes immediately, the next three wait one gap each.
        assert time.monotonic() - start >= 0.06

    def test_zero_delay_does_not_wait(self):
        gate = RequestGate(0)
        start = time.monotonic()
        for _ in range(50):
            gate.wait_turn()
        assert time.monotonic() - start < 0.05

    def test_gap_holds_across_threads(self):
        gate = RequestGate(0.02)
        starts: list[float] = []
        lock = threading.Lock()

        def _go() -> None:
            gate.wait_turn()
            with lock:
                starts.append(time.monotonic())

        threads = [threading.Thread(target=_go) for _ in range(4)]
        begin = time.monotonic()
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        # Concurrency widens the pipe; it must not defeat the pacing.
        assert max(starts) - begin >= 0.06
