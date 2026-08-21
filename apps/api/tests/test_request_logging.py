"""Every request gets one attributable line; every crash gets a body.

Records are inspected as event dicts rather than rendered text: structlog
hands the stdlib formatter the dict as ``record.msg``, so a plain handler
on the root logger sees the structure without re-parsing JSON. The
rendering itself is covered in ``test_logging.py``.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.conftest import INTERNAL_TOKEN


class _EventCapture(logging.Handler):
    """Collects the structlog event dicts passing through the root logger."""

    def __init__(self) -> None:
        super().__init__()
        self.events: list[dict] = []

    def emit(self, record: logging.LogRecord) -> None:
        if isinstance(record.msg, dict):
            self.events.append(record.msg)

    def of(self, event: str) -> list[dict]:
        return [e for e in self.events if e.get("event") == event]


@pytest.fixture
def logged_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[TestClient, _EventCapture]]:
    """An app with a route that always raises, plus a log capture.

    ``raise_server_exceptions=False`` because Starlette re-raises after
    running the handler so the server can log it — without this the test
    would see the RuntimeError instead of the 500 a client would get.
    """
    monkeypatch.setenv("SVR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SVR_STORAGE", "local")
    monkeypatch.setenv("SVR_STORAGE_PREFIX", "")
    monkeypatch.setenv("SVR_INTERNAL_TOKEN", INTERNAL_TOKEN)
    monkeypatch.setenv("SVR_CATALOGUE_WARM_ON_STARTUP", "false")

    from svr_api.config import get_settings

    get_settings.cache_clear()

    from svr_api.main import create_app

    app = create_app()

    @app.get("/_boom")
    async def boom() -> None:
        raise RuntimeError("kaboom")

    capture = _EventCapture()
    root = logging.getLogger()
    root.addHandler(capture)
    try:
        with TestClient(app, raise_server_exceptions=False) as client:
            yield client, capture
    finally:
        root.removeHandler(capture)


def test_request_line_carries_status_duration_and_identity(
    logged_client: tuple[TestClient, _EventCapture],
) -> None:
    client, capture = logged_client

    assert client.get("/jobs/does-not-exist").status_code == 404

    (line,) = capture.of("http.request")
    assert line["status_code"] == 404
    assert line["method"] == "GET"
    assert line["path"] == "/jobs/does-not-exist"
    assert isinstance(line["duration_ms"], float)
    assert line["request_id"]


def test_health_probes_stay_out_of_the_stream_at_info(
    logged_client: tuple[TestClient, _EventCapture],
) -> None:
    client, capture = logged_client

    assert client.get("/healthz").status_code == 200

    assert capture.of("http.request") == []


def test_request_ids_are_per_request(
    logged_client: tuple[TestClient, _EventCapture],
) -> None:
    client, capture = logged_client

    client.get("/jobs/one")
    client.get("/jobs/two")

    ids = {line["request_id"] for line in capture.of("http.request")}
    assert len(ids) == 2


def test_unhandled_exception_returns_the_error_shape_the_front_end_parses(
    logged_client: tuple[TestClient, _EventCapture],
) -> None:
    client, _ = logged_client

    response = client.get("/_boom")

    assert response.status_code == 500
    assert response.json() == {
        "detail": {"code": "internal", "message": "Something went wrong. Try again."}
    }


def test_unhandled_exception_is_logged_with_traceback_and_request_id(
    logged_client: tuple[TestClient, _EventCapture],
) -> None:
    client, capture = logged_client

    client.get("/_boom")

    (crash,) = capture.of("api.unhandled")
    assert crash["path"] == "/_boom"
    assert isinstance(crash["exc_info"], RuntimeError)

    # The crash and the request line are joinable: that is the whole
    # point of binding an id the caller never sees.
    (line,) = capture.of("http.request")
    assert line["status_code"] == 500
    assert crash["request_id"] == line["request_id"]
