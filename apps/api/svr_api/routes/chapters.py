"""Chapter ingestion, and serving what has already been built.

``POST /chapters`` is deliberately inert. Vanga no longer fetches
chapters from third-party sites, so there is no URL to submit and
nothing to enqueue; the upload flow that replaces ingestion lands
separately. Everything downstream of a job that already exists — its
manifest and its page images (§4.7 / §4.8) — is untouched by that, and
lives here as before.
"""

from __future__ import annotations

import asyncio
import json
import mimetypes
from pathlib import PurePosixPath

import structlog
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse

from svr_api.jobs import keys
from svr_api.jobs.registry import JobRegistry
from svr_api.schemas import CreateChapterRequest, JobState, JobStatus, Manifest

logger = structlog.get_logger(__name__)

router = APIRouter(tags=["chapters"])


@router.post("/chapters", response_model=JobStatus)
async def create_chapter(payload: CreateChapterRequest) -> JobStatus:
    # The submission machinery this route used to run — rate limiting,
    # queue-depth gating, the cache/resume ladder — lives in git history
    # and returns with the upload flow. Until then every submission gets
    # the same answer, so the client can render one honest error state.
    raise HTTPException(
        status_code=503,
        detail={
            "code": "ingestion_disabled",
            "message": (
                "Chapter ingestion is disabled while Vanga moves to "
                "user-supplied content."
            ),
        },
    )


async def _discard_job(registry: JobRegistry, job_id: str) -> None:
    """Forget a job completely, in memory and in storage.

    Evicting from memory alone is not enough in either direction:
    ``create`` refuses a job whose ``status.json`` still exists, so a
    rebuild would fail; and ``fetch`` re-hydrates from storage, so the
    next request would resurrect the very entry we just dropped.
    Whatever partial artifacts exist are garbage either way — the job is
    about to be rebuilt or is already unusable.
    """
    await asyncio.to_thread(registry.storage.delete_prefix, keys.job_prefix(job_id))
    registry.evict(job_id)


# ── Manifest + page image serving (§4.7 / §4.8) ──────────────────────────


_ALLOWED_IMAGE_SUFFIXES = frozenset({".webp", ".jpg", ".jpeg", ".png"})


@router.get(
    "/chapters/{job_id}/manifest",
    response_model=Manifest,
    responses={409: {"description": "Job exists but has published no manifest."}},
)
async def get_manifest(job_id: str, request: Request):
    """Serve the chapter manifest, complete or not.

    The gate is "has a manifest been published", not "is the job ready".
    The worker republishes after every detection batch, and a manifest
    with ``complete: false`` is exactly what the reader needs to open the
    chapter early and fill it in as batches land (§4.7).

    A ``failed`` job is refused even if it published partial batches: its
    manifest can never complete, and 409-with-status is how the client
    learns to stop polling and show the error instead.
    """
    registry: JobRegistry = request.app.state.registry
    status = await registry.fetch(job_id)
    if status is None:
        raise HTTPException(status_code=404, detail="job not found")
    # The reader re-fetches an incomplete manifest every 2.5s for as long
    # as it is open, so this is the steadiest signal a reading client
    # gives off (§4.16).
    registry.touch(job_id)

    def _conflict() -> JSONResponse:
        # Return the current status so the client can react (e.g. re-open SSE).
        return JSONResponse(
            status_code=409,
            content={
                "detail": "job not ready",
                "status": json.loads(status.model_dump_json()),
            },
        )

    if status.state == JobState.failed:
        return _conflict()

    try:
        raw_bytes = await asyncio.to_thread(
            registry.storage.get_bytes, keys.manifest_key(job_id)
        )
    except KeyError as e:
        if status.state != JobState.ready:
            # Still downloading, or detecting its first batch — nothing
            # has been published yet. Normal, and not an error.
            return _conflict()
        # The job says ready but its artifacts are gone — swept, or
        # deleted by hand. Forget it rather than serving a 500 forever:
        # 404 is the truth, and eviction lets a re-submit rebuild it.
        logger.warning("manifest.missing", job_id=job_id, action="discarding")
        await _discard_job(registry, job_id)
        raise HTTPException(status_code=404, detail="job not found") from e

    raw = json.loads(raw_bytes)
    # Rewrite pages_base so the reader iframe can fetch images regardless
    # of where the reader HTML itself is hosted (§4.8). The stored value
    # stays relative so the standalone `svr-reader serve` CLI keeps
    # working.
    raw["pages_base"] = f"/chapters/{job_id}/pages"
    # An incomplete manifest is re-fetched on a timer by the reader, and
    # the URL never changes — so it must not be served from a heuristic
    # browser cache, or the chapter would appear to stop filling in.
    headers = {"Cache-Control": "no-store"} if not raw.get("complete", True) else None
    return JSONResponse(content=raw, headers=headers)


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

    # Turning a page is the most direct evidence a human is reading this
    # chapter, and it happens throughout detection: every page image is
    # uploaded before the *first* manifest is published, so all of them
    # are fetchable from the moment the chapter opens rather than only
    # once it is `ready`. Counting it means presence does not rest solely
    # on the reader's poll timer, which a backgrounded tab throttles.
    registry.touch(job_id)

    key = keys.page_key(job_id, filename)
    storage = registry.storage

    # Spaces: hand the browser a short-lived signed URL and get out of the
    # way — the bucket stays private and no page bytes flow through the
    # API. Local disk can't presign, so we serve the bytes ourselves.
    url = await asyncio.to_thread(
        storage.presigned_url, key, settings.presigned_ttl_seconds
    )
    if url is not None:
        # Without an explicit lifetime every request re-resolves to a
        # *fresh* signed URL, which defeats the browser cache — the reader
        # preloads neighbouring pages, and each page turn would refetch
        # the image it just warmed. Half the signature TTL keeps any
        # cached redirect pointing at a URL with plenty of life left.
        return RedirectResponse(
            url,
            status_code=307,
            headers={
                "Cache-Control": f"private, max-age={settings.presigned_ttl_seconds // 2}"
            },
        )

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
