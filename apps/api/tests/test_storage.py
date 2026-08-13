"""Contract tests for the Storage backends.

The same suite runs against every backend, which is the point: the
Spaces path is the one that ships, and it is only trustworthy if it
satisfies exactly the contract the local backend does.

``LocalStorage`` runs always. ``SpacesStorage`` runs only when real
credentials are configured, so CI and offline development stay hermetic.
Credentials are read the same way the app reads them — ``apps/api/.env``,
overridable by the environment — so configuring ``.env`` once is enough::

    .venv/bin/python -m pytest apps/api/tests/test_storage.py -q

Each Spaces run works under a unique ``test/{uuid}/`` prefix and deletes
it afterwards, so concurrent runs cannot collide and nothing is left
behind in the bucket.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest
from svr_api.config import Settings
from svr_api.storage import (
    LocalStorage,
    SpacesStorage,
    Storage,
    StorageError,
    build_storage,
)

from svr.core.paths import REPO_ROOT

# The app resolves .env relative to its own working directory (uvicorn is
# started from apps/api/), which pytest — run from the repo root — would
# otherwise miss. Anchor explicitly rather than depending on cwd.
_API_ENV = REPO_ROOT / "apps" / "api" / ".env"
_CREDS = Settings(_env_file=_API_ENV) if _API_ENV.exists() else Settings()
_HAS_SPACES_CREDS = bool(_CREDS.spaces_key and _CREDS.spaces_secret)


@pytest.fixture(
    params=[
        "local",
        pytest.param(
            "spaces",
            marks=pytest.mark.skipif(
                not _HAS_SPACES_CREDS,
                reason="set SVR_SPACES_KEY/SVR_SPACES_SECRET in apps/api/.env",
            ),
        ),
    ]
)
def storage(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[Storage]:
    if request.param == "local":
        yield LocalStorage(tmp_path)
        return

    # A unique prefix per run, torn down afterwards: these tests must never
    # collide with each other or leave litter in a bucket that also holds
    # real dev/ and prod/ artifacts.
    backend = SpacesStorage(
        bucket=_CREDS.spaces_bucket,
        region=_CREDS.spaces_region,
        endpoint_url=_CREDS.spaces_endpoint,
        access_key=_CREDS.spaces_key,
        secret_key=_CREDS.spaces_secret,
        prefix=f"test/{uuid.uuid4().hex}/",
    )
    try:
        yield backend
    finally:
        backend.delete_prefix("")


class TestRoundTrip:
    def test_put_then_get_bytes(self, storage: Storage):
        storage.put_bytes("jobs/a/status.json", b'{"ok":true}', "application/json")
        assert storage.get_bytes("jobs/a/status.json") == b'{"ok":true}'

    def test_put_overwrites(self, storage: Storage):
        storage.put_bytes("k.txt", b"first", "text/plain")
        storage.put_bytes("k.txt", b"second", "text/plain")
        assert storage.get_bytes("k.txt") == b"second"

    def test_get_missing_raises_keyerror(self, storage: Storage):
        with pytest.raises(KeyError):
            storage.get_bytes("nope.json")

    def test_put_file_then_download_to(self, storage: Storage, tmp_path: Path):
        src = tmp_path / "src.webp"
        src.write_bytes(b"\x00\x01binary\xff")
        storage.put_file("jobs/a/pages/001.webp", src)

        dest = tmp_path / "out" / "001.webp"
        storage.download_to("jobs/a/pages/001.webp", dest)
        assert dest.read_bytes() == b"\x00\x01binary\xff"

    def test_download_missing_raises_keyerror(self, storage: Storage, tmp_path: Path):
        with pytest.raises(KeyError):
            storage.download_to("nope.webp", tmp_path / "x.webp")


class TestExists:
    def test_true_after_put(self, storage: Storage):
        storage.put_bytes("a/b.json", b"{}", "application/json")
        assert storage.exists("a/b.json")

    def test_false_for_missing(self, storage: Storage):
        assert not storage.exists("a/missing.json")

    def test_false_for_prefix_of_a_key(self, storage: Storage):
        """A directory-ish prefix is not itself an object.

        The registry uses exists() on ``status.json`` to decide whether a
        job is a duplicate; a prefix answering True would reject every
        job whose id shares a leading path segment.
        """
        storage.put_bytes("a/b.json", b"{}", "application/json")
        assert not storage.exists("a")


class TestListPrefix:
    def test_lists_nested_keys(self, storage: Storage):
        storage.put_bytes("jobs/a/status.json", b"{}", "application/json")
        storage.put_bytes("jobs/a/pages/001.webp", b"x", "image/webp")
        storage.put_bytes("jobs/b/status.json", b"{}", "application/json")

        assert set(storage.list_prefix("jobs/")) == {
            "jobs/a/status.json",
            "jobs/a/pages/001.webp",
            "jobs/b/status.json",
        }

    def test_scopes_to_prefix(self, storage: Storage):
        storage.put_bytes("jobs/a/status.json", b"{}", "application/json")
        storage.put_bytes("jobs/b/status.json", b"{}", "application/json")
        assert set(storage.list_prefix("jobs/a/")) == {"jobs/a/status.json"}

    def test_missing_prefix_is_empty_not_an_error(self, storage: Storage):
        assert list(storage.list_prefix("jobs/")) == []


class TestDeletePrefix:
    def test_removes_everything_under_it(self, storage: Storage):
        storage.put_bytes("jobs/a/status.json", b"{}", "application/json")
        storage.put_bytes("jobs/a/pages/001.webp", b"x", "image/webp")
        storage.put_bytes("jobs/b/status.json", b"{}", "application/json")

        storage.delete_prefix("jobs/a/")

        assert list(storage.list_prefix("jobs/")) == ["jobs/b/status.json"]

    def test_missing_prefix_is_a_noop(self, storage: Storage):
        storage.delete_prefix("jobs/gone/")  # must not raise


class TestPresignedUrl:
    def test_local_returns_none_so_caller_serves_bytes(self, tmp_path: Path):
        backend = LocalStorage(tmp_path)
        backend.put_bytes("jobs/a/pages/001.webp", b"x", "image/webp")
        assert backend.presigned_url("jobs/a/pages/001.webp", 60) is None

    @pytest.mark.skipif(not _HAS_SPACES_CREDS, reason="needs Spaces credentials")
    def test_spaces_url_fetches_the_object(self, storage: Storage):
        if not isinstance(storage, SpacesStorage):
            pytest.skip("local backend covered above")
        import urllib.request

        storage.put_bytes("jobs/a/pages/001.webp", b"page-bytes", "image/webp")
        url = storage.presigned_url("jobs/a/pages/001.webp", 60)
        assert url is not None
        with urllib.request.urlopen(url) as resp:  # noqa: S310 — our own URL
            assert resp.read() == b"page-bytes"


class TestLocalAtomicity:
    def test_partial_writes_are_not_visible_as_keys(self, tmp_path: Path):
        """``.tmp`` scratch from an interrupted put must never list as a key.

        LocalStorage writes tmp-then-rename; a crash between the two
        leaves the file behind, and listing it would make the registry
        try to parse it as a job.
        """
        backend = LocalStorage(tmp_path)
        backend.put_bytes("jobs/a/status.json", b"{}", "application/json")
        (tmp_path / "jobs" / "a" / "status.json.tmp").write_bytes(b"half")

        assert list(backend.list_prefix("jobs/")) == ["jobs/a/status.json"]


class TestBuildStorage:
    def test_local_backend_by_default(self, tmp_path: Path):
        settings = Settings(storage="local", data_dir=tmp_path)
        assert isinstance(build_storage(settings), LocalStorage)

    def test_spaces_without_credentials_refuses_to_build(self):
        """A misconfigured deploy must fail at boot, not on the first PUT."""
        settings = Settings(storage="spaces", spaces_key=None, spaces_secret=None)
        with pytest.raises(StorageError, match="SVR_SPACES_KEY"):
            build_storage(settings)


class TestStoragePrefixNormalization:
    def test_missing_trailing_slash_is_added(self):
        assert Settings(storage_prefix="dev").storage_prefix == "dev/"

    def test_existing_trailing_slash_is_kept(self):
        assert Settings(storage_prefix="dev/").storage_prefix == "dev/"

    def test_empty_stays_empty(self):
        """Empty means "no prefix" — appending a slash would root every
        key under a directory literally named ``/``."""
        assert Settings(storage_prefix="").storage_prefix == ""
