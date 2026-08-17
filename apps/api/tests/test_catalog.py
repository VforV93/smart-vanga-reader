"""Catalog storage: zip round-trips and metadata, over LocalStorage.

No app or network here — the catalog is a thin layer over the Storage
protocol, so a filesystem-backed store exercises everything real code
paths do.
"""

from __future__ import annotations

import io
import time
import zipfile
from pathlib import Path

import pytest
from svr_api import catalog
from svr_api.storage import LocalStorage

from svr.download.base import ChapterMeta


@pytest.fixture
def storage(tmp_path: Path) -> LocalStorage:
    return LocalStorage(tmp_path)


def _pages(dir_: Path, n: int = 3) -> Path:
    dir_.mkdir(parents=True, exist_ok=True)
    for i in range(1, n + 1):
        (dir_ / f"{i:03d}.webp").write_bytes(f"page-{i}".encode())
    # A non-page file the pipeline writes; must not end up in the zip.
    (dir_ / "manifest.json").write_text("{}")
    return dir_


_META = ChapterMeta(series="Jujutsu Kaisen", chapter="45", title="Sage", page_count=3)


class TestPackUnpack:
    def test_round_trips_pages_and_metadata(self, tmp_path: Path):
        packed = catalog.pack_chapter(_pages(tmp_path / "in"), _META, "https://x/viewer/1")
        out = tmp_path / "out"
        meta = catalog.unpack_chapter(packed, out)

        assert meta == _META
        files = sorted(p.name for p in out.iterdir())
        assert files == ["001.webp", "002.webp", "003.webp"]
        assert (out / "002.webp").read_bytes() == b"page-2"

    def test_excludes_non_page_files(self, tmp_path: Path):
        packed = catalog.pack_chapter(_pages(tmp_path / "in"), _META, "u")
        names = zipfile.ZipFile(io.BytesIO(packed)).namelist()
        assert "manifest.json" not in names
        assert "chapter.json" in names  # the metadata record is ours

    def test_stores_images_uncompressed(self, tmp_path: Path):
        # WebP/JPEG are already compressed; deflating them wastes CPU.
        packed = catalog.pack_chapter(_pages(tmp_path / "in"), _META, "u")
        with zipfile.ZipFile(io.BytesIO(packed)) as zf:
            page = zf.getinfo("001.webp")
            assert page.compress_type == zipfile.ZIP_STORED

    def test_rejects_a_path_traversal_entry(self, tmp_path: Path):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as zf:
            zf.writestr("chapter.json", '{"series":"x","chapter":"1","page_count":0}')
            zf.writestr("../escape.webp", b"nope")
        with pytest.raises(ValueError, match="unsafe path"):
            catalog.unpack_chapter(buffer.getvalue(), tmp_path / "out")

    def test_missing_metadata_record_is_an_error(self, tmp_path: Path):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as zf:
            zf.writestr("001.webp", b"x")
        with pytest.raises(ValueError, match="metadata"):
            catalog.unpack_chapter(buffer.getvalue(), tmp_path / "out")


class TestStoreFetch:
    def test_store_then_fetch(self, storage: LocalStorage, tmp_path: Path):
        catalog.store_chapter(storage, 1001292, _pages(tmp_path / "in"), _META, "u")

        assert catalog.has_chapter(storage, 1001292)
        out = tmp_path / "out"
        meta = catalog.fetch_chapter(storage, 1001292, out)
        assert meta == _META
        assert len(list(out.glob("*.webp"))) == 3

    def test_fetch_absent_returns_none(self, storage: LocalStorage, tmp_path: Path):
        assert catalog.fetch_chapter(storage, 999, tmp_path / "out") is None
        assert not catalog.has_chapter(storage, 999)

    def test_zip_lands_under_the_catalog_namespace(
        self, storage: LocalStorage, tmp_path: Path
    ):
        catalog.store_chapter(storage, 42, _pages(tmp_path / "in"), _META, "u")
        keys = list(storage.list_prefix(catalog.CATALOG_ROOT))
        assert keys == ["catalog/mangaplus/chapters/42.zip"]


class TestCatalogIndex:
    """The cached, searchable view of the index."""

    def _index(self, storage: LocalStorage, entries, ttl=60.0):
        catalog.write_index(storage, entries)
        return catalog.CatalogIndex(storage, ttl_seconds=ttl)

    def test_searches_by_name(self, storage: LocalStorage):
        idx = self._index(storage, [
            {"title_id": 1, "name": "One Piece", "author": "Oda"},
            {"title_id": 2, "name": "Naruto", "author": "Kishimoto"},
        ])
        assert [e["title_id"] for e in idx.search("one piece")] == [1]

    def test_searches_by_author(self, storage: LocalStorage):
        idx = self._index(storage, [{"title_id": 1, "name": "X", "author": "Kishimoto"}])
        assert len(idx.search("kishimoto")) == 1

    def test_ranks_exact_then_prefix_then_substring(self, storage: LocalStorage):
        idx = self._index(storage, [
            {"title_id": 1, "name": "The One Piece Companion", "author": ""},
            {"title_id": 2, "name": "One Piece Party", "author": ""},
            {"title_id": 3, "name": "One Piece", "author": ""},
        ])
        assert [e["title_id"] for e in idx.search("one piece")] == [3, 2, 1]

    def test_folds_accents_and_case(self, storage: LocalStorage):
        idx = self._index(storage, [{"title_id": 1, "name": "Jūjutsu Kaisen", "author": ""}])
        assert len(idx.search("jujutsu")) == 1
        assert len(idx.search("JUJUTSU")) == 1

    def test_blank_query_matches_nothing(self, storage: LocalStorage):
        idx = self._index(storage, [{"title_id": 1, "name": "One Piece", "author": ""}])
        assert idx.search("   ") == []

    def test_honours_limit(self, storage: LocalStorage):
        idx = self._index(
            storage, [{"title_id": i, "name": f"Title {i}", "author": ""} for i in range(20)]
        )
        assert len(idx.search("title", limit=5)) == 5

    def test_reads_storage_once_while_fresh(self, storage: LocalStorage):
        """Search runs per keystroke; it must not re-read the index each time."""
        idx = self._index(storage, [{"title_id": 1, "name": "One Piece", "author": ""}])
        idx.search("one")
        # Change the stored index behind its back — a fresh cache ignores it.
        catalog.write_index(storage, [{"title_id": 9, "name": "Other", "author": ""}])
        assert [e["title_id"] for e in idx.search("one")] == [1]

    def test_refreshes_after_ttl(self, storage: LocalStorage):
        idx = self._index(storage, [{"title_id": 1, "name": "One Piece", "author": ""}], ttl=0.0)
        idx.search("one")
        catalog.write_index(storage, [{"title_id": 9, "name": "One Punch", "author": ""}])
        time.sleep(0.01)
        assert [e["title_id"] for e in idx.search("one")] == [9]

    def test_missing_index_is_empty_not_an_error(self, storage: LocalStorage):
        idx = catalog.CatalogIndex(storage)
        assert idx.search("anything") == []
        assert idx.title_count() == 0

    def test_a_failed_refresh_keeps_serving_the_old_copy(self, storage: LocalStorage):
        idx = self._index(storage, [{"title_id": 1, "name": "One Piece", "author": ""}], ttl=0.0)
        idx.search("one")

        class Broken:
            def get_bytes(self, key):
                raise OSError("spaces is down")

        idx._storage = Broken()  # noqa: SLF001 — simulating a mid-life outage
        time.sleep(0.01)
        assert [e["title_id"] for e in idx.search("one")] == [1]


class TestMetadata:
    def test_title_round_trips(self, storage: LocalStorage):
        record = {"title_id": 100034, "name": "Jujutsu Kaisen", "chapters": []}
        catalog.write_title(storage, record)
        assert catalog.read_title(storage, 100034) == record

    def test_absent_title_is_none(self, storage: LocalStorage):
        assert catalog.read_title(storage, 1) is None

    def test_index_round_trips(self, storage: LocalStorage):
        entries = [{"title_id": 1, "name": "A"}, {"title_id": 2, "name": "B"}]
        catalog.write_index(storage, entries)
        assert catalog.read_index(storage) == entries

    def test_absent_index_is_empty(self, storage: LocalStorage):
        assert catalog.read_index(storage) == []
