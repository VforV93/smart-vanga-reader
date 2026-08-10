"""Smoke test: the app boots and /healthz responds."""

from __future__ import annotations

import os

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def client() -> TestClient:
    # Skip the ~1 GB model preload for a fast smoke boot.
    os.environ["SVR_WARM_MODEL"] = "false"
    from svr_api.config import get_settings
    get_settings.cache_clear()

    from svr_api.main import create_app

    app = create_app()
    with TestClient(app) as c:  # triggers the lifespan
        yield c


def test_healthz_returns_ok(client: TestClient):
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_openapi_lists_healthz(client: TestClient):
    r = client.get("/openapi.json")
    assert r.status_code == 200
    paths = r.json().get("paths", {})
    assert "/healthz" in paths
