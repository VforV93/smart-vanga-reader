"""One line, one JSON object — for every logger in the process.

The point of the shared configuration is that a log collector can parse
the stream without knowing which library emitted a given line, so these
tests assert on the *rendered stdout*, not on structlog's event dicts:
the bug they guard against (structlog rendering JSON while stdlib records
fell through to bare text) was invisible at the event-dict level.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator

import pytest
import structlog
from svr_api.logging import configure_logging


@pytest.fixture(autouse=True)
def restore_logging() -> Iterator[None]:
    """Rebind the root handler to the real stdout afterwards.

    Each test points it at pytest's captured stream, which is torn down
    when the test ends.
    """
    yield
    configure_logging()


def _emitted(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return [line for line in capsys.readouterr().out.splitlines() if line.strip()]


def test_json_format_covers_structlog_and_stdlib(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging("INFO", "json")

    structlog.get_logger("via.structlog").info("test.structlog", job_id="abc123")
    logging.getLogger("via.stdlib").warning("test.stdlib caller=%s", "1.2.3.4")

    lines = _emitted(capsys)
    assert len(lines) == 2
    records = [json.loads(line) for line in lines]

    structlog_record, stdlib_record = records
    assert structlog_record["event"] == "test.structlog"
    assert structlog_record["job_id"] == "abc123"
    assert structlog_record["level"] == "info"
    assert structlog_record["logger"] == "via.structlog"
    assert "timestamp" in structlog_record

    # The printf record renders through the same chain: interpolated,
    # levelled, timestamped, and named — not a bare message.
    assert stdlib_record["event"] == "test.stdlib caller=1.2.3.4"
    assert stdlib_record["level"] == "warning"
    assert stdlib_record["logger"] == "via.stdlib"
    assert "timestamp" in stdlib_record


def test_json_format_renders_tracebacks_inline(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A traceback must not become a dozen unparseable lines."""
    configure_logging("INFO", "json")

    try:
        raise RuntimeError("kaboom")
    except RuntimeError:
        structlog.get_logger("via.structlog").exception("test.failed")

    lines = _emitted(capsys)
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record["level"] == "error"
    assert "RuntimeError: kaboom" in record["exception"]


def test_contextvars_are_merged_into_every_line(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging("INFO", "json")

    structlog.contextvars.bind_contextvars(request_id="deadbeef")
    try:
        structlog.get_logger("via.structlog").info("test.bound")
    finally:
        structlog.contextvars.clear_contextvars()

    record = json.loads(_emitted(capsys)[0])
    assert record["request_id"] == "deadbeef"


def test_level_is_honoured(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("WARNING", "json")

    structlog.get_logger("via.structlog").info("test.quiet")
    logging.getLogger("via.stdlib").debug("test.quieter")
    logging.getLogger("via.stdlib").error("test.loud")

    lines = _emitted(capsys)
    assert len(lines) == 1
    assert json.loads(lines[0])["event"] == "test.loud"


def test_console_format_is_human_output(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO", "console")

    structlog.get_logger("via.structlog").info("test.console", job_id="abc123")

    line = _emitted(capsys)[0]
    with pytest.raises(json.JSONDecodeError):
        json.loads(line)
    assert "test.console" in line
    assert "abc123" in line


def test_uvicorn_access_log_is_silenced() -> None:
    """Our own `http.request` line replaces it, with more in it."""
    configure_logging("INFO", "json")

    access = logging.getLogger("uvicorn.access")
    assert access.handlers == []
    assert access.propagate is False


def test_reconfiguring_does_not_duplicate_lines(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging("INFO", "json")
    configure_logging("INFO", "json")

    structlog.get_logger("via.structlog").info("test.once")

    assert len(_emitted(capsys)) == 1
