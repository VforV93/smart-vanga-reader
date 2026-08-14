"""Tests for repo-root resolution.

The override exists because of a real deployment failure: installed into
site-packages, the parents[3] arithmetic lands on the Python prefix, so
a relative ``SVR_DATA_DIR=data`` resolved to
``/usr/local/lib/python3.12/data`` inside the container.
"""

from __future__ import annotations

import importlib
from pathlib import Path

import pytest

import svr.core.paths as paths


def test_anchor_leaves_absolute_paths_alone():
    assert paths.anchor_to_repo(Path("/etc/hosts")) == Path("/etc/hosts")


def test_anchor_passes_none_through():
    assert paths.anchor_to_repo(None) is None


def test_relative_paths_resolve_under_the_root():
    assert paths.anchor_to_repo(Path("data")) == paths.REPO_ROOT / "data"


def test_env_override_wins(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Containers set SVR_REPO_ROOT because the inferred root is wrong there."""
    monkeypatch.setenv("SVR_REPO_ROOT", str(tmp_path))
    reloaded = importlib.reload(paths)
    try:
        assert tmp_path.resolve() == reloaded.REPO_ROOT
        assert reloaded.anchor_to_repo(Path("data")) == tmp_path.resolve() / "data"
    finally:
        monkeypatch.delenv("SVR_REPO_ROOT")
        importlib.reload(paths)


def test_without_the_override_the_root_is_the_checkout(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.delenv("SVR_REPO_ROOT", raising=False)
    reloaded = importlib.reload(paths)
    assert (reloaded.REPO_ROOT / "pyproject.toml").is_file()
