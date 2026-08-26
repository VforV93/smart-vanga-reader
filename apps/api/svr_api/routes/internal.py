"""Worker-facing endpoints. Not part of the browser API.

Two calls make up the whole worker protocol:

    GET  /internal/jobs/next          — long-poll for a claim
    POST /internal/jobs/{id}/status   — push a status update

Both require ``Authorization: Bearer <SVR_INTERNAL_TOKEN>``. The token is
shared with the worker out of band (App Platform secrets locally, the
same ``.env`` in dev). Without it, anything that can reach the API could
drain the queue or forge job progress.

These routes are excluded from the OpenAPI schema: they are not part of
the wire contract the frontend is generated from, and leaking their
shape into ``api.generated.ts`` would imply they are.
"""

from __future__ import annotations

import contextlib
import secrets
import time

import structlog
from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from svr_api.jobs.queue import JobQueue
from svr_api.jobs.registry import JobRegistry
from svr_api.schemas import TERMINAL_STATES, JobStatus, JobStatusUpdate, QueuedJob

logger = structlog.get_logger(__name__)

router = APIRouter(prefix="/internal", tags=["internal"], include_in_schema=False)

_bearer = HTTPBearer(auto_error=False)


async def require_internal_token(
    request: Request,
    # B008: a call in a default is exactly how FastAPI declares a
    # dependency — the framework resolves it per-request, not at import.
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),  # noqa: B008
) -> None:
    """Reject anything without the shared worker token.

    Compared with :func:`secrets.compare_digest` so a wrong token cannot
    be recovered a byte at a time from response timing.
    """
    expected: str = request.app.state.settings.internal_token
    if credentials is None or not secrets.compare_digest(
        credentials.credentials, expected
    ):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="invalid internal token",
        )


@router.get(
    "/jobs/next",
    response_model=QueuedJob,
    dependencies=[Depends(require_internal_token)],
    responses={204: {"description": "No job became available before the timeout."}},
)
async def next_job(request: Request, wait: float = 25.0):
    """Long-poll for the next queued job a client still wants.

    Returns 204 rather than blocking forever so the connection is
    refreshed regularly — App Platform (and most proxies) will drop an
    idle request eventually, and a worker that re-polls on a schedule is
    easier to reason about than one nursing a dead socket.

    Jobs whose reader left before the job was claimed are failed as
    ``abandoned`` and skipped rather than handed over. A chapter costs
    minutes of the worker's only CPU, so processing one nobody has open
    is not merely wasted: it is what queues the *next* reader behind it.
    The skip is self-targeting — a job can only go idle by waiting
    longer than the threshold, which only happens when the queue is
    already deep.

    Every skip shares one deadline, so a run of abandoned jobs cannot
    stretch the hold past ``wait``.
    """
    queue: JobQueue = request.app.state.queue
    registry: JobRegistry = request.app.state.registry
    settings = request.app.state.settings

    deadline = time.monotonic() + min(wait, settings.claim_wait_max_seconds)
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return Response(status_code=status.HTTP_204_NO_CONTENT)

        job = await queue.claim(timeout=remaining)
        if job is None:
            return Response(status_code=status.HTTP_204_NO_CONTENT)

        if not registry.is_abandoned(job.job_id, settings.job_abandoned_seconds):
            logger.info("internal.claim", job_id=job.job_id, depth=queue.depth())
            return job

        logger.info("internal.claim.abandoned", job_id=job.job_id, depth=queue.depth())
        # KeyError means the registry never knew this job, which takes a
        # process replacement between submit and claim. Nothing to fail,
        # and nothing to hand a worker either.
        with contextlib.suppress(KeyError):
            await registry.abandon(job.job_id)


@router.post(
    "/jobs/{job_id}/status",
    response_model=JobStatus,
    dependencies=[Depends(require_internal_token)],
)
async def push_status(
    job_id: str, update: JobStatusUpdate, request: Request
) -> JobStatus:
    """Apply a worker's status update, or tell it to stop.

    Routed through the same ``registry.update`` the in-process pipeline
    used, so persistence, throttling, and SSE fan-out behave identically
    — the split changed who calls it, not what it does.

    This is also the only way to reach a *running* job. Workers have no
    ingress, so there is nowhere to push a cancellation to; the response
    is the channel. A job whose reader left is dropped here and the
    worker, which checks this answer at each stage boundary, unwinds
    within one detection batch instead of spending the rest of the
    chapter on nobody.
    """
    registry: JobRegistry = request.app.state.registry
    settings = request.app.state.settings
    status = await registry.fetch(job_id)
    if status is None:
        raise HTTPException(status_code=404, detail="job not found")

    if status.state not in TERMINAL_STATES and registry.is_abandoned(
        job_id, settings.job_abandoned_seconds
    ):
        logger.info("internal.preempt", job_id=job_id, state=status.state.value)
        return await registry.abandon(job_id)

    if status.error is not None and status.error.code == "abandoned":
        # Already dropped, and the worker is mid-batch so it has not
        # reached the boundary where it looks. Repeat the verdict rather
        # than let its in-flight heartbeats mutate a terminal job.
        # Scoped to `abandoned` on purpose: a reaped `interrupted` job
        # whose worker turns out to be alive should still be able to
        # finish and report ready.
        return status

    return await registry.update(job_id, **update.applied_fields())
