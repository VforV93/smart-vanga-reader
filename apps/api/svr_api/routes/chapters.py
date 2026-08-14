"""POST /chapters — submit a MangaKatana chapter URL for processing.

Cache semantics live here (§4.9): existing jobs — including failed ones
— are returned as-is with 200. Fresh submissions return 202.
"""

from __future__ import annotations

import asyncio
import importlib.metadata
import json
import logging
import mimetypes
from pathlib import PurePosixPath

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse

from svr.download.mangakatana import InvalidUrlError
from svr_api.jobs import keys
from svr_api.jobs.ids import job_id_for, normalize_url
from svr_api.jobs.queue import JobQueue
from svr_api.jobs.registry import JobRegistry
from svr_api.schemas import CreateChapterRequest, JobStatus, Manifest, QueuedJob

logger = logging.getLogger(__name__)

router = APIRouter(tags=["chapters"])


@router.post("/chapters", response_model=JobStatus)
async def create_chapter(
    payload: CreateChapterRequest,
    request: Request,
    response: Response,
) -> JobStatus:
    registry: JobRegistry = request.app.state.registry
    settings = request.app.state.settings
    queue: JobQueue = request.app.state.queue

    try:
        normalized = normalize_url(str(payload.url), settings.allowed_hosts)
    except InvalidUrlError as e:
        raise HTTPException(
            status_code=400,
            detail={"code": "invalid_url", "message": str(e)},
        )

    job_id = job_id_for(normalized)

    async with registry.create_lock:
        # fetch(), not get(): a job processed before the last restart is
        # still a cache hit — its status.json outlived the process.
        existing = await registry.fetch(job_id)
        if existing is not None:
            response.status_code = 200  # cache hit / join in-flight
            return existing

        try:
            pipeline_version = importlib.metadata.version("smart-vanga-reader")
        except importlib.metadata.PackageNotFoundError:
            pipeline_version = "unknown"

        # `model` is left unset: this process loads no detector, so the
        # only honest answer comes from the worker that claims the job.
        status = await registry.create(
            job_id=job_id,
            source_url=normalized,
            pipeline_version=pipeline_version,
        )

    await queue.put(QueuedJob(job_id=job_id, source_url=normalized))
    response.status_code = 202
    return status


# ── Manifest + page image serving (§4.7 / §4.8) ──────────────────────────


_ALLOWED_IMAGE_SUFFIXES = frozenset({".webp", ".jpg", ".jpeg", ".png"})


@router.get(
    "/chapters/{job_id}/manifest",
    response_model=Manifest,
    responses={409: {"description": "Job exists but is not ready yet."}},
)
async def get_manifest(job_id: str, request: Request):
    registry: JobRegistry = request.app.state.registry
    status = await registry.fetch(job_id)
    if status is None:
        raise HTTPException(status_code=404, detail="job not found")
    if status.state.value != "ready":
        # Return the current status so the client can react (e.g. re-open SSE).
        return JSONResponse(
            status_code=409,
            content={
                "detail": "job not ready",
                "status": json.loads(status.model_dump_json()),
            },
        )

    try:
        raw_bytes = await asyncio.to_thread(
            registry.storage.get_bytes, keys.manifest_key(job_id)
        )
    except KeyError as e:
        raise HTTPException(
            status_code=500, detail="manifest missing from storage"
        ) from e

    raw = json.loads(raw_bytes)
    # Rewrite pages_base so the reader iframe can fetch images regardless
    # of where the reader HTML itself is hosted (§4.8). The stored value
    # stays relative so the standalone `svr-reader serve` CLI keeps
    # working.
    raw["pages_base"] = f"/chapters/{job_id}/pages"
    return JSONResponse(content=raw)


@router.get("/chapters/{job_id}/pages/{filename}")
async def get_page_image(job_id: str, filename: str, request: Request):
    registry: JobRegistry = request.app.state.registry
    settings = request.app.state.settings
    if await registry.fetch(job_id) is None:
        raise HTTPException(status_code=404, detail="job not found")

    # Reject anything that looks like path traversal — a filename must be
    # a plain basename with an allowed image extension. Checked before the
    # key is built, so a crafted name can never escape the job's prefix.
    safe = PurePosixPath(filename)
    if safe.name != filename or safe.suffix.lower() not in _ALLOWED_IMAGE_SUFFIXES:
        raise HTTPException(status_code=400, detail="invalid filename")

    key = keys.page_key(job_id, filename)
    storage = registry.storage

    # Spaces: hand the browser a short-lived signed URL and get out of the
    # way — the bucket stays private and no page bytes flow through the
    # API. Local disk can't presign, so we serve the bytes ourselves.
    url = await asyncio.to_thread(
        storage.presigned_url, key, settings.presigned_ttl_seconds
    )
    if url is not None:
        return RedirectResponse(url, status_code=307)

    try:
        data = await asyncio.to_thread(storage.get_bytes, key)
    except KeyError as e:
        raise HTTPException(status_code=404, detail="page not found") from e

    # Pages are immutable once written — safe to cache aggressively.
    return Response(
        content=data,
        media_type=_media_type_for(filename),
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )


def _media_type_for(filename: str) -> str:
    return mimetypes.guess_type(filename)[0] or "application/octet-stream"
