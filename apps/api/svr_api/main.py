"""FastAPI application entry-point.

Boots the app with:
    * settings loaded from env / .env
    * artifact storage (local disk or DigitalOcean Spaces)
    * the job registry, recovered from storage
    * the queue workers claim from
    * CORS middleware (dev only; prod is same-origin)
    * a ``/healthz`` endpoint

**No model is loaded here.** Inference lives in ``apps/worker``, which
means this process never imports torch — a small, fast-booting container
that can be redeployed without touching the ML environment (§18 of the
deployment note). Jobs are enqueued and a worker claims them over
``/internal/*``.

This file stays lean — its job is orchestration, not endpoint logic.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

import structlog
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from svr_api.config import Settings, get_settings
from svr_api.jobs.queue import InMemoryQueue, JobQueue
from svr_api.jobs.registry import JobRegistry
from svr_api.logging import configure_logging
from svr_api.ratelimit import RateLimiter
from svr_api.routes import chapters as chapters_routes
from svr_api.routes import internal as internal_routes
from svr_api.routes import jobs as jobs_routes
from svr_api.storage import build_storage

logger = structlog.get_logger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    if not settings.internal_token:
        raise RuntimeError(
            "SVR_INTERNAL_TOKEN is required — it guards the /internal/* endpoints "
            "workers claim jobs from. Generate one with `openssl rand -hex 32` and "
            "set the same value on the API and the worker."
        )

    logger.info(
        "api.startup",
        storage=settings.storage,
        storage_prefix=settings.storage_prefix,
        data_dir=str(settings.data_dir),
    )

    storage = build_storage(settings)
    app.state.storage = storage

    registry = JobRegistry(storage, tick_hz=settings.sse_tick_hz)
    app.state.registry = registry

    queue = InMemoryQueue()
    app.state.queue = queue
    # Non-terminal jobs → failed(interrupted) (§4.11), except those that
    # published a manifest: storage holds their pages and predictions, so
    # they go back on the queue as continuations rather than dying with
    # the process that was running them (§4.17).
    for job in registry.load_from_storage():
        await queue.put_continuation(job)
    app.state.submit_limiter = RateLimiter(
        capacity=settings.submit_limit,
        per_seconds=settings.submit_window_seconds,
    )
    app.state.settings = settings

    reaper = asyncio.create_task(_reap_loop(registry, app.state.queue, settings))

    yield

    reaper.cancel()
    with suppress(asyncio.CancelledError):
        await reaper
    logger.info("api.shutdown")


async def _reap_loop(
    registry: JobRegistry, queue: JobQueue, settings: Settings
) -> None:
    """Periodically drop jobs that nothing is going to finish.

    Two ways that happens, and they are not the same failure. A worker
    can die holding a claim — the common case being a redeploy
    terminating the outgoing container mid-chapter — and the queue is
    in-process, so nothing else notices; the job sits in ``detecting``
    forever and, because a non-terminal job is still a cache hit,
    re-submitting the chapter cannot recover it either. Or the *client*
    can vanish mid-upload, leaving a job in ``downloading`` waiting for
    page bytes that will never arrive. Both end up stuck; only the first
    is anyone's fault, which is why they get different error codes.

    The queue is passed in because a job that handed its remaining
    batches back is ``detecting`` with no owner and nothing reporting,
    which is indistinguishable from a dead worker unless you can see it
    waiting in the low lane.
    """
    while True:
        try:
            await asyncio.sleep(settings.reap_interval_seconds)
            reaped = await registry.reap_stale(
                settings.job_stale_seconds, queue.pending_ids()
            )
            if reaped:
                logger.warning("api.reaped", jobs=reaped)
            stalled = await registry.abandon_idle_uploads(
                settings.job_abandoned_seconds
            )
            if stalled:
                logger.info("api.uploads_abandoned", jobs=stalled)
        except asyncio.CancelledError:
            raise
        except Exception:
            # A sweep that raises must not kill the loop; the next tick
            # should still run.
            logger.exception("api.reap_failed")


def create_app() -> FastAPI:
    settings = get_settings()
    # Before the app object exists, so nothing this process logs — ours,
    # uvicorn's or a library's — escapes in a second format.
    configure_logging(settings.log_level, settings.log_format)

    app = FastAPI(
        title="Smart Vanga Reader API",
        version="0.0.1",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def _limit_body_size(request, call_next):
        """Refuse oversized bodies before they are buffered.

        Two caps, because one request carries bulk data and the rest do
        not: a page upload gets ``max_page_bytes``, everything else the
        far smaller ``max_request_bytes``. Matched on the path rather
        than the resolved route, since middleware runs before routing —
        and scoped tightly enough that no other endpoint inherits the
        larger allowance.

        Only Content-Length is checked: streaming the body to measure it
        would defeat the purpose. The upload handler re-checks the length
        it actually received, which is the only cap a chunked request
        without a declared length can be held to.
        """
        limit = (
            settings.max_page_bytes
            if request.method == "PUT"
            and chapters_routes.PAGE_UPLOAD_PATH.match(request.url.path)
            else settings.max_request_bytes
        )
        declared = request.headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > limit:
            return JSONResponse(
                status_code=413,
                content={
                    "detail": {
                        "code": "request_too_large",
                        "message": "Request body too large.",
                    }
                },
            )
        return await call_next(request)

    @app.middleware("http")
    async def _request_context(request: Request, call_next):
        """Bind request identity for the duration, then log one line.

        Added last, so it wraps every other middleware and sees the
        request the way the client did. The bound context is what makes
        a log line attributable: without it, a warning from deep inside
        the registry names no request.

        ``duration_ms`` is time-to-response-start, which for the SSE
        stream means time to the first byte, not the life of the stream.

        Deliberately not logged: request bodies and client IPs. The
        submission route already logs the forwarding chain it rate-limits
        on, and that is the only place the IP is load-bearing.
        """
        request_id = uuid.uuid4().hex[:8]
        request.state.request_id = request_id
        structlog.contextvars.clear_contextvars()
        structlog.contextvars.bind_contextvars(
            request_id=request_id,
            method=request.method,
            path=request.url.path,
        )
        # App Platform probes /healthz every few seconds. At INFO those
        # probes would be most of the stream and none of the signal, so
        # they drop to DEBUG — still there when a probe starts failing
        # and someone turns SVR_LOG_LEVEL down.
        emit = logger.debug if request.url.path == "/healthz" else logger.info
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            # Logged here rather than left to the handler below so the
            # request line exists for failures too; the traceback is the
            # handler's job.
            logger.warning(
                "http.request",
                status_code=500,
                duration_ms=round((time.perf_counter() - started) * 1000, 1),
            )
            raise
        else:
            emit(
                "http.request",
                status_code=response.status_code,
                duration_ms=round((time.perf_counter() - started) * 1000, 1),
            )
            return response
        finally:
            structlog.contextvars.clear_contextvars()

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        """Turn an unattributed 500 into one traceback plus a typed body.

        Starlette's default renders a plain-text traceback that no log
        collector can parse, and hands the client a bare 500 the front
        end cannot read. ``request_id`` is passed explicitly: this runs
        outside the middleware above, whose context is already cleared.
        """
        logger.error(
            "api.unhandled",
            request_id=getattr(request.state, "request_id", None),
            method=request.method,
            path=request.url.path,
            exc_info=exc,
        )
        return JSONResponse(
            status_code=500,
            content={
                "detail": {
                    "code": "internal",
                    "message": "Something went wrong. Try again.",
                }
            },
        )

    @app.get("/healthz", tags=["meta"])
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(chapters_routes.router)
    app.include_router(jobs_routes.router)
    app.include_router(internal_routes.router)

    return app


app = create_app()
