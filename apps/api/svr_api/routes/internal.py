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

import logging
import secrets

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from svr_api.jobs.queue import JobQueue
from svr_api.jobs.registry import JobRegistry
from svr_api.schemas import JobStatus, JobStatusUpdate, QueuedJob

logger = logging.getLogger(__name__)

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
    """Long-poll for the next queued job.

    Returns 204 rather than blocking forever so the connection is
    refreshed regularly — App Platform (and most proxies) will drop an
    idle request eventually, and a worker that re-polls on a schedule is
    easier to reason about than one nursing a dead socket.
    """
    queue: JobQueue = request.app.state.queue
    job = await queue.claim(timeout=wait)
    if job is None:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    logger.info("internal.claim job_id=%s depth=%d", job.job_id, queue.depth())
    return job


@router.post(
    "/jobs/{job_id}/status",
    response_model=JobStatus,
    dependencies=[Depends(require_internal_token)],
)
async def push_status(
    job_id: str, update: JobStatusUpdate, request: Request
) -> JobStatus:
    """Apply a worker's status update.

    Routed through the same ``registry.update`` the in-process pipeline
    used, so persistence, throttling, and SSE fan-out behave identically
    — the split changed who calls it, not what it does.
    """
    registry: JobRegistry = request.app.state.registry
    if await registry.fetch(job_id) is None:
        raise HTTPException(status_code=404, detail="job not found")
    return await registry.update(job_id, **update.applied_fields())
