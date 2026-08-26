"""POST /chapters — submit a MangaKatana chapter URL for processing.

Cache semantics live here (§4.9): existing jobs — including failed ones
— are returned as-is with 200. Fresh submissions return 202.
"""

from __future__ import annotations

import asyncio
import importlib.metadata
import json
import mimetypes
from pathlib import PurePosixPath

import structlog
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse

from svr.download.base import InvalidUrlError
from svr_api.jobs import keys
from svr_api.jobs.ids import job_id_for, normalize_url
from svr_api.jobs.queue import JobQueue
from svr_api.jobs.registry import JobRegistry
from svr_api.ratelimit import RateLimiter, client_ip
from svr_api.schemas import (
    RETRYABLE_ERROR_CODES,
    CreateChapterRequest,
    JobState,
    JobStatus,
    Manifest,
    QueuedJob,
)

logger = structlog.get_logger(__name__)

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
    limiter: RateLimiter = request.app.state.submit_limiter

    caller = client_ip(request, settings.trusted_proxy_hops)
    # Logged on every submission, not just rejections: the forwarding
    # chain is the input the limiter keys on, and getting it wrong fails
    # *open* — silently, with every request looking fine.
    logger.info(
        "chapters.submit",
        client=caller,
        xff=request.headers.get("x-forwarded-for"),
        real_ip=request.headers.get("x-real-ip"),
        peer=request.client.host if request.client else None,
    )
    if not limiter.allow(caller):
        logger.warning("chapters.rate_limited", client=caller)
        raise HTTPException(
            status_code=429,
            detail={
                "code": "rate_limited",
                "message": "Too many chapters submitted. Try again later.",
            },
            headers={"Retry-After": str(limiter.retry_after())},
        )

    # Depth is checked before the job is created so a rejected submission
    # leaves nothing behind — no status.json for a job that never queued.
    # fresh_depth, not depth: this is abuse protection on *submissions*,
    # and counting continuations here would let the remaining batches of
    # chapters already being read reject new ones — the exact inversion
    # the two lanes exist to prevent.
    if queue.fresh_depth() >= settings.max_queue_depth:
        logger.warning("chapters.queue_full", depth=queue.fresh_depth())
        raise HTTPException(
            status_code=503,
            detail={
                "code": "queue_full",
                "message": "The queue is full. Try again in a few minutes.",
            },
            headers={"Retry-After": "300"},
        )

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
        if existing is not None and not await _is_reusable(registry, existing):
            if await _has_manifest(registry, job_id):
                # Half a chapter is still most of a chapter. A published
                # manifest means the pages are in storage and some batches
                # are detected, so throwing it away would re-download and
                # re-panel work that is sitting right there — and the
                # delete_prefix that does the throwing away is a network
                # round-trip per object, inside this lock, blocking every
                # other submission behind it.
                logger.info("chapters.resuming", job_id=job_id)
                status = await registry.resume(job_id)
                # Low lane: this chapter is already openable, so a
                # submission that is not takes precedence (§4.17).
                await queue.put_continuation(
                    QueuedJob(job_id=job_id, source_url=normalized, resume=True)
                )
                response.status_code = 200
                return status

            # Nothing salvageable: the artifacts are gone, or the job died
            # before it ever published. Either would otherwise be served
            # forever as a cache hit nobody can escape.
            logger.warning("chapters.stale_cache", job_id=job_id, action="rebuilding")
            await _discard_job(registry, job_id)
            existing = None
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


async def _is_reusable(registry: JobRegistry, status: JobStatus) -> bool:
    """Whether a cached job should be returned instead of rebuilding.

    Two cases are not reusable:

    * ``ready`` with no manifest — the artifacts were swept or deleted,
      so returning it sends the reader to a chapter that cannot load.
      One HEAD per cache hit, far cheaper than that outcome.
    * a failure in ``RETRYABLE_ERROR_CODES`` — the job never reached a
      verdict. Its worker died mid-run (``interrupted``), or it was
      skipped at claim because nobody was waiting for it any more
      (``abandoned``). §4.9 refuses to auto-retry failures so that a
      genuine one (``chapter_not_found``, ``download_failed``) isn't
      blindly re-run, but that reasoning does not apply when nothing was
      ever decided. Without this, a chapter stranded by a redeploy — or
      one the reader simply closed too early — stays permanently
      unreadable, since the error card offers no retry either.
    """
    if status.state == JobState.failed:
        return status.error is None or status.error.code not in RETRYABLE_ERROR_CODES
    if status.state != JobState.ready:
        return True
    return await asyncio.to_thread(
        registry.storage.exists, keys.manifest_key(status.job_id)
    )


async def _has_manifest(registry: JobRegistry, job_id: str) -> bool:
    """Whether this job published enough to be worth resuming.

    One HEAD. A manifest exists only after a detection batch completed,
    and it is published *after* the page upload has been awaited — so its
    presence means both the pages and at least one batch of predictions
    are durable, which is exactly what a continuation needs.
    """
    return await asyncio.to_thread(
        registry.storage.exists, keys.manifest_key(job_id)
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
