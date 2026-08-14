"""Tests for fetching model weights out of storage.

Run against LocalStorage: the Storage contract is already verified
against real Spaces in the API suite, so what matters here is the sync
logic — caching, atomicity, and what happens when the checkpoint isn't
there.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from svr_api.storage import LocalStorage
from svr_worker.weights import (
    WeightsNotFoundError,
    ensure_local_weights,
    weights_prefix,
)


@pytest.fixture
def storage(tmp_path: Path) -> LocalStorage:
    return LocalStorage(tmp_path / "bucket")


def _publish(storage: LocalStorage, name: str, revision: str) -> None:
    prefix = weights_prefix(name, revision)
    storage.put_bytes(f"{prefix}config.json", b'{"arch":"detr"}', "application/json")
    storage.put_bytes(f"{prefix}model.safetensors", b"\x00weights", "application/octet-stream")
    storage.put_bytes(f"{prefix}preprocessor_config.json", b"{}", "application/json")


class TestPrefix:
    def test_is_environment_free(self):
        """Checkpoints are shared across dev/prod, not scoped to one."""
        assert weights_prefix("magi_v2_ultra", "step-12000") == (
            "models/magi_v2_ultra/step-12000/"
        )


class TestDownload:
    def test_fetches_every_file(self, storage: LocalStorage, tmp_path: Path):
        _publish(storage, "magi_v2_ultra", "step-12000")
        dest = ensure_local_weights(
            storage=storage,
            name="magi_v2_ultra",
            revision="step-12000",
            cache_root=tmp_path / "cache",
        )
        assert sorted(p.name for p in dest.iterdir()) == [
            "config.json",
            "model.safetensors",
            "preprocessor_config.json",
        ]
        assert (dest / "model.safetensors").read_bytes() == b"\x00weights"

    def test_path_includes_name_and_revision(
        self, storage: LocalStorage, tmp_path: Path
    ):
        """Two revisions must be able to coexist in one cache."""
        _publish(storage, "magi_v2_ultra", "step-12000")
        _publish(storage, "magi_v2_ultra", "final")
        cache = tmp_path / "cache"
        a = ensure_local_weights(
            storage=storage, name="magi_v2_ultra", revision="step-12000", cache_root=cache
        )
        b = ensure_local_weights(
            storage=storage, name="magi_v2_ultra", revision="final", cache_root=cache
        )
        assert a != b
        assert a.is_dir() and b.is_dir()

    def test_missing_checkpoint_names_the_fix(
        self, storage: LocalStorage, tmp_path: Path
    ):
        """Boot-time failure should say how to resolve it."""
        with pytest.raises(WeightsNotFoundError, match="upload_model.py"):
            ensure_local_weights(
                storage=storage,
                name="magi_v2_ultra",
                revision="nope",
                cache_root=tmp_path / "cache",
            )


class TestCaching:
    def test_second_call_does_not_redownload(
        self, storage: LocalStorage, tmp_path: Path
    ):
        _publish(storage, "magi_v2_ultra", "step-12000")
        cache = tmp_path / "cache"
        kwargs = dict(
            name="magi_v2_ultra", revision="step-12000", cache_root=cache
        )
        first = ensure_local_weights(storage=storage, **kwargs)

        downloads = 0
        original = storage.download_to

        def counting(key: str, path: Path) -> None:
            nonlocal downloads
            downloads += 1
            original(key, path)

        storage.download_to = counting  # type: ignore[method-assign]
        second = ensure_local_weights(storage=storage, **kwargs)

        assert second == first
        assert downloads == 0

    def test_empty_cache_dir_is_not_treated_as_a_hit(
        self, storage: LocalStorage, tmp_path: Path
    ):
        """An empty directory is not a checkpoint."""
        _publish(storage, "magi_v2_ultra", "step-12000")
        cache = tmp_path / "cache"
        (cache / "magi_v2_ultra" / "step-12000").mkdir(parents=True)

        dest = ensure_local_weights(
            storage=storage,
            name="magi_v2_ultra",
            revision="step-12000",
            cache_root=cache,
        )
        assert (dest / "model.safetensors").exists()


class TestAtomicity:
    def test_interrupted_download_leaves_no_usable_cache(
        self, storage: LocalStorage, tmp_path: Path
    ):
        """The failure that must never happen quietly.

        A half-downloaded checkpoint left in place would be treated as a
        cache hit on the next boot, and the model load would fail far
        from the real cause.
        """
        _publish(storage, "magi_v2_ultra", "step-12000")
        cache = tmp_path / "cache"

        calls = 0
        original = storage.download_to

        def failing(key: str, path: Path) -> None:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("connection reset mid-download")
            original(key, path)

        storage.download_to = failing  # type: ignore[method-assign]
        with pytest.raises(OSError):
            ensure_local_weights(
                storage=storage,
                name="magi_v2_ultra",
                revision="step-12000",
                cache_root=cache,
            )

        assert not (cache / "magi_v2_ultra" / "step-12000").exists()
        # And no staging litter left behind either.
        assert list(cache.glob(".*partial")) == []

        # A retry after the transient failure must succeed cleanly.
        storage.download_to = original  # type: ignore[method-assign]
        dest = ensure_local_weights(
            storage=storage,
            name="magi_v2_ultra",
            revision="step-12000",
            cache_root=cache,
        )
        assert (dest / "model.safetensors").read_bytes() == b"\x00weights"


class TestResolveWeights:
    """Which directory the detector is actually pointed at."""

    def _settings(self, **over):
        from svr_worker.config import WorkerSettings

        return WorkerSettings(internal_token="tok", storage="local", **over)

    def test_magi_v2_needs_no_checkpoint(self, storage: LocalStorage):
        """It loads from the HuggingFace hub, not from our bucket."""
        from svr_worker import models

        assert models.resolve_weights(self._settings(detector="magi_v2"), storage) is None

    def test_local_source_uses_the_configured_path(
        self, storage: LocalStorage, tmp_path: Path
    ):
        from svr_worker import models

        s = self._settings(
            detector="magi_v2_ultra",
            model_source="local",
            magi_v2_ultra_weights=tmp_path / "somewhere" / "step-12000",
        )
        assert models.resolve_weights(s, storage) == tmp_path / "somewhere" / "step-12000"

    def test_spaces_source_downloads_by_revision(
        self, storage: LocalStorage, tmp_path: Path
    ):
        from svr_worker import models

        _publish(storage, "magi_v2_ultra", "step-12000")
        s = self._settings(
            detector="magi_v2_ultra",
            model_source="spaces",
            model_revision="step-12000",
            model_cache_dir=tmp_path / "cache",
        )
        dest = models.resolve_weights(s, storage)
        assert dest is not None
        assert (dest / "model.safetensors").exists()

    def test_local_source_without_a_path_is_a_clear_error(self, storage: LocalStorage):
        from svr_worker import models

        s = self._settings(
            detector="magi_v2_ultra", model_source="local", magi_v2_ultra_weights=None
        )
        with pytest.raises(RuntimeError, match="SVR_MAGI_V2_ULTRA_WEIGHTS"):
            models.resolve_weights(s, storage)

    def test_reported_revision_follows_the_source(self, tmp_path: Path):
        """ModelInfo must name what was actually loaded."""
        from svr_worker import models

        class Bare:
            _device = "cpu"

        fetched = self._settings(
            detector="magi_v2_ultra", model_source="spaces", model_revision="final"
        )
        assert models.describe(Bare(), fetched)[0] == "final"

        local = self._settings(
            detector="magi_v2_ultra",
            model_source="local",
            magi_v2_ultra_weights=tmp_path / "runs" / "step-9000",
        )
        assert models.describe(Bare(), local)[0] == "step-9000"
