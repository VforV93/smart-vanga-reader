"""GET /jobs/{id} — polling snapshot + SSE stream (§4.7)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from sse_starlette.sse import EventSourceResponse

from svr_api.jobs.registry import JobRegistry
from svr_api.schemas import JobStatus

router = APIRouter(tags=["jobs"])


@router.get("/jobs/{job_id}", response_model=JobStatus)
async def get_job(job_id: str, request: Request) -> JobStatus:
    registry: JobRegistry = request.app.state.registry
    status = await registry.fetch(job_id)
    if status is None:
        raise HTTPException(status_code=404, detail="job not found")
    # The reader's own mount hits this (read.tsx → recordChapterView), so
    # it is the first thing to prove a client is still there after the
    # home page closed its stream.
    registry.touch(job_id)
    return status


@router.get("/jobs/{job_id}/events")
async def job_events(job_id: str, request: Request) -> EventSourceResponse:
    """SSE stream of status updates.

    Emits ``event: status`` for every state change and every (throttled)
    progress tick. The connection closes cleanly after a terminal state.
    """
    registry: JobRegistry = request.app.state.registry
    # fetch() hydrates the in-memory cache, which subscribe() reads from.
    if await registry.fetch(job_id) is None:
        raise HTTPException(status_code=404, detail="job not found")
    registry.touch(job_id)

    async def stream():
        async for status in registry.subscribe(job_id):
            yield {
                "event": "status",
                # ISO timestamp as id — good enough for Last-Event-ID
                # semantics (client can compare against the freshest
                # snapshot from GET /jobs/{id} after reconnect).
                "id": status.updated_at.isoformat(),
                "data": status.model_dump_json(),
            }

    return EventSourceResponse(stream())
