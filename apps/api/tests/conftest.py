"""Shared pytest fixtures for the api test suite."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def api_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Boot the app pointed at an isolated ``data_dir`` and with the
    model preload disabled so tests stay hermetic and fast.

    The predictor is a tiny stub — no torch involved — so the download
    → detect stages can be short-circuited by tests that patch
    ``app.state.run_pipeline``.
    """
    monkeypatch.setenv("SVR_WARM_MODEL", "false")
    monkeypatch.setenv("SVR_DATA_DIR", str(tmp_path))
    # Pin the detector so tests don't drift when the app default changes.
    monkeypatch.setenv("SVR_DETECTOR", "magi_v2")

    from svr_api.config import get_settings

    get_settings.cache_clear()

    from svr_api.main import create_app

    app = create_app()

    with TestClient(app) as client:
        yield client
