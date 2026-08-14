"""Shared pytest fixtures for the api test suite."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

INTERNAL_TOKEN = "test-internal-token"


@pytest.fixture
def api_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Boot the app against an isolated local ``data_dir``.

    Nothing here loads a model: since the worker split the API process
    never imports torch, so the suite is hermetic by construction rather
    than by stubbing a predictor.

    No worker is attached, so submitted jobs sit in ``queued`` on the
    in-memory queue. Tests that need a terminal state drive the registry
    directly, or post to ``/internal/jobs/{id}/status`` the way a real
    worker would.
    """
    monkeypatch.setenv("SVR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SVR_STORAGE", "local")
    monkeypatch.setenv("SVR_STORAGE_PREFIX", "")
    monkeypatch.setenv("SVR_INTERNAL_TOKEN", INTERNAL_TOKEN)

    from svr_api.config import get_settings

    get_settings.cache_clear()

    from svr_api.main import create_app

    app = create_app()

    with TestClient(app) as client:
        yield client


@pytest.fixture
def worker_auth() -> dict[str, str]:
    """Headers a worker would send to the internal endpoints."""
    return {"Authorization": f"Bearer {INTERNAL_TOKEN}"}
