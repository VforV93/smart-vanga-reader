"""One logging configuration for both deployables.

The API and the worker used to carry byte-identical copies of a structlog
setup that only half worked: structlog was pointed at a ``PrintLogger``,
while every real call site used ``logging.getLogger`` — so structlog's
JSON never applied to the records that mattered, and uvicorn's own
loggers added a third format on top. Three shapes in one stream is not
something a log aggregator can parse.

The fix is to make stdlib the single transport. structlog formats but
does not print (``ProcessorFormatter.wrap_for_formatter``), and one
:class:`structlog.stdlib.ProcessorFormatter` on the root handler renders
*everything* — structlog calls, stdlib calls from this codebase, and
foreign records from uvicorn/httpx/botocore — through the same chain.

``json`` is the deployed format (App Platform forwards stdout to Better
Stack, which parses one JSON object per line); ``console`` is for
``make dev``, where a human reads the terminal.
"""

from __future__ import annotations

import logging
import sys
from typing import Literal

import structlog

LogFormat = Literal["json", "console"]

# Applied to structlog calls before they reach the formatter, and to
# foreign stdlib records inside it, so both arrive with the same keys.
_SHARED_PROCESSORS: list[structlog.typing.Processor] = [
    structlog.contextvars.merge_contextvars,
    structlog.stdlib.add_log_level,
    structlog.stdlib.add_logger_name,
    structlog.processors.TimeStamper(fmt="iso"),
    structlog.processors.StackInfoRenderer(),
]

# The handler this module owns, so re-entering the function replaces it
# instead of stacking a second copy of every line. Foreign root handlers
# are left alone — pytest attaches one per test to capture output.
_handler: logging.Handler | None = None


def configure_logging(level: str = "INFO", fmt: LogFormat = "json") -> None:
    """Install the shared chain on the root logger. Call once, at boot.

    Re-entrant: the test suite boots several apps in one process.
    """
    structlog.configure(
        processors=[
            *_SHARED_PROCESSORS,
            # Hands the event dict to the stdlib formatter instead of
            # rendering it here — that is what merges the two streams.
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    renderer: structlog.typing.Processor
    if fmt == "console":
        renderer = structlog.dev.ConsoleRenderer()
    else:
        renderer = structlog.processors.JSONRenderer()

    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=_SHARED_PROCESSORS,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            structlog.processors.format_exc_info,
            renderer,
        ],
    )

    global _handler
    root = logging.getLogger()
    if _handler is not None:
        root.removeHandler(_handler)
    _handler = logging.StreamHandler(sys.stdout)
    _handler.setFormatter(formatter)
    root.addHandler(_handler)
    root.setLevel(level.upper())

    # uvicorn installs its own handlers with its own format. Strip them
    # and let the records propagate to the root handler above.
    for name in ("uvicorn", "uvicorn.error"):
        uvicorn_logger = logging.getLogger(name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True

    # The access log is replaced by our own `http.request` line, which
    # carries the request id and duration uvicorn's does not.
    access = logging.getLogger("uvicorn.access")
    access.handlers.clear()
    access.propagate = False
