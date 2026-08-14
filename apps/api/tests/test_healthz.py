"""Smoke test: the app boots and /healthz responds."""

from __future__ import annotations

from fastapi.testclient import TestClient


def test_healthz_returns_ok(api_client: TestClient):
    r = api_client.get("/healthz")
    assert r.status_code == 200
    assert r.json() == {"status": "ok"}


def test_openapi_lists_healthz(api_client: TestClient):
    r = api_client.get("/openapi.json")
    assert r.status_code == 200
    paths = r.json().get("paths", {})
    assert "/healthz" in paths


def test_internal_routes_stay_out_of_the_wire_contract(api_client: TestClient):
    """/internal/* is the worker protocol, not the browser API.

    It must not reach api.generated.ts — publishing it would imply the
    frontend may call it, and it is bearer-token territory.
    """
    paths = api_client.get("/openapi.json").json().get("paths", {})
    assert not [p for p in paths if p.startswith("/internal")]
