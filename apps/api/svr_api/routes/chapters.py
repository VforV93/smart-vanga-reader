"""Chapter ingestion, and serving what has already been built.

Ingestion is a negotiation followed by an upload, because the API
cannot fetch anything itself any more (§4.10) and because most pages of
most chapters have already been panelled for somebody:

    POST /chapters                          — here is my page list
      → 202 { status, needed_pages }        — send me only these
    PUT  /chapters/{id}/pages/{page_hash}   — raw image bytes, one per page
      → 200 JobStatus                       — queued once the last one lands

The page hash is the whole protocol. It names the job (§4.9), it is the
key the cross-user prediction cache is looked up by, and it is verified
against the body on arrival — a page whose bytes do not hash to the name
it was uploaded under is rejected, which is what stops a submission from
writing a chosen answer into a cache other people read.

Everything downstream of a job that already exists — its manifest and
its page images (§4.7 / §4.8) — is unchanged by any of that, and lives
here as before.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.metadata
import json
import mimetypes
import re
from pathlib import PurePosixPath

import structlog
from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse

from svr_api.jobs import keys
from svr_api.jobs.ids import chapter_id_for
from svr_api.jobs.queue import JobQueue
from svr_api.jobs.registry import JobRegistry
from svr_api.ratelimit import RateLimiter, client_ip
from svr_api.schemas import (
    RETRYABLE_ERROR_CODES,
    ChapterSubmitResponse,
    CreateChapterRequest,
    JobState,
    JobStatus,
    Manifest,
    PageManifest,
    QueuedJob,
)
from svr_api.storage import Storage

logger = structlog.get_logger(__name__)

router = APIRouter(tags=["chapters"])

# The upload route is the one request in the API that carries bulk
# bytes, so the body-size middleware has to be able to recognise it
# without resolving the route. Kept next to the route it describes.
PAGE_UPLOAD_PATH = re.compile(r"^/chapters/[^/]+/pages/[^/]+$")

# Cache probes per submission are one round-trip each and a chapter can
# declare hundreds. Running them concurrently turns a 400-page
# negotiation from minutes into seconds; bounding the concurrency stops
# it opening 400 connections to Spaces to do it.
_CACHE_PROBE_CONCURRENCY = 16


@router.post(
    "/chapters",
    response_model=ChapterSubmitResponse,
    status_code=202,
    responses={
        200: {
            "model": ChapterSubmitResponse,
            "description": (
                "An existing job: a cache hit, one already in flight, or "
                "a half-panelled chapter picked back up."
            ),
        }
    },
)
async def create_chapter(
    payload: CreateChapterRequest,
    request: Request,
    response: Response,
) -> ChapterSubmitResponse:
    """Negotiate a chapter: identify it, then ask for what is missing."""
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
        pages=len(payload.pages),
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

    if len(payload.pages) > settings.max_pages_per_chapter:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "too_many_pages",
                "message": (
                    f"A chapter may have at most "
                    f"{settings.max_pages_per_chapter} pages; this one has "
                    f"{len(payload.pages)}."
                ),
            },
        )

    # The same rules the worker's assembly enforces, checked here so a
    # client bug is a 422 at submit instead of an `internal` failure
    # minutes later on the worker: names are plain basenames, unique by
    # stem (predictions are keyed by stem, so 001.jpg and 001.png would
    # collide on one file).
    bad = _invalid_page_names(p.name for p in payload.pages)
    if bad:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "invalid_page_names",
                "message": (
                    "Page names must be unique plain filenames; offending: "
                    + ", ".join(repr(n) for n in bad[:5])
                ),
            },
        )

    hashes = [p.hash for p in payload.pages]
    job_id = chapter_id_for(hashes)

    # The whole ladder runs under the lock, including the cache probes.
    # They cost about a second on a long chapter, against a submission
    # budget of ten per client per hour — cheap next to letting two tabs
    # create the same job, or letting a join read a page list that is
    # still being written.
    async with registry.create_lock:
        # fetch(), not get(): a job processed before the last restart is
        # still a cache hit — its status.json outlived the process.
        existing = await registry.fetch(job_id)
        if existing is not None and not await _is_reusable(registry, existing):
            if await _has_manifest(registry, job_id):
                # Half a chapter is still most of a chapter. A published
                # manifest means some batches are detected, so throwing
                # it away would re-upload and re-panel work that is
                # sitting right there — and the delete_prefix that does
                # the throwing away is a network round-trip per object,
                # inside this lock, blocking every other submission
                # behind it.
                needed = await _needed_pages(
                    registry.storage, settings, job_id, hashes
                )
                if needed:
                    # The uploads this continuation would assemble from
                    # are gone (an external sweep — retryable failures
                    # keep them). Re-queueing anyway would fail
                    # `interrupted` on a loop no resubmission escapes,
                    # so collect the missing pages first; the last PUT
                    # enqueues as usual.
                    logger.warning(
                        "chapters.resume_missing_uploads",
                        job_id=job_id,
                        missing=len(needed),
                    )
                    registry.expect_uploads(job_id, needed)
                    status = await registry.update(
                        job_id,
                        state=JobState.downloading,
                        message=(
                            f"Waiting for {len(needed)} of {len(hashes)} pages…"
                        ),
                        error=None,
                    )
                    response.status_code = 200
                    return ChapterSubmitResponse(
                        status=status, needed_pages=needed
                    )
                logger.info("chapters.resuming", job_id=job_id)
                status = await registry.resume(job_id)
                # Low lane: this chapter is already openable, so a
                # submission that is not takes precedence (§4.17).
                await queue.put_continuation(QueuedJob(job_id=job_id, resume=True))
                response.status_code = 200
                return ChapterSubmitResponse(status=status, needed_pages=[])

            # Nothing salvageable: the artifacts are gone, or the job died
            # before it ever published. Either would otherwise be served
            # forever as a cache hit nobody can escape.
            logger.warning("chapters.stale_cache", job_id=job_id, action="rebuilding")
            await _discard_job(registry, job_id)
            existing = None

        if existing is not None:
            response.status_code = 200  # cache hit / join in-flight
            # A chapter still collecting pages tells the joining client
            # what is outstanding, so a reopened tab can finish an upload
            # it started. Any other state is already past needing bytes.
            # The pending-upload tally is deliberately left alone: it
            # belongs to the client that is mid-upload, and re-seeding it
            # from storage could resurrect a page that client just sent.
            needed = (
                await _needed_pages(registry.storage, settings, job_id, hashes)
                if existing.state is JobState.downloading
                else []
            )
            return ChapterSubmitResponse(status=existing, needed_pages=needed)

        try:
            pipeline_version = importlib.metadata.version("smart-vanga-reader")
        except importlib.metadata.PackageNotFoundError:
            pipeline_version = "unknown"

        # `model` is left unset: this process loads no detector, so the
        # only honest answer comes from the worker that claims the job.
        status = await registry.create(
            job_id=job_id,
            chapter=payload.chapter,
            pipeline_version=pipeline_version,
        )

        needed = await _needed_pages(registry.storage, settings, job_id, hashes)
        # Written before the client is told what to send, so a page can
        # never arrive for a job whose page list is not durable yet.
        await asyncio.to_thread(
            registry.storage.put_bytes,
            keys.pages_manifest_key(job_id),
            PageManifest(chapter=payload.chapter, pages=payload.pages)
            .model_dump_json(indent=2)
            .encode(),
            "application/json",
        )

        if needed:
            registry.expect_uploads(job_id, needed)
            status = await registry.update(
                job_id,
                state=JobState.downloading,
                message=f"Waiting for {len(needed)} of {len(hashes)} pages…",
            )
        else:
            # Every page has been panelled for somebody already, so there
            # is nothing to upload and nothing to wait for.
            logger.info("chapters.fully_cached", job_id=job_id, pages=len(hashes))
            await queue.put(QueuedJob(job_id=job_id))

    return ChapterSubmitResponse(status=status, needed_pages=needed)


@router.put("/chapters/{job_id}/pages/{page_hash}", response_model=JobStatus)
async def upload_page(
    job_id: str, page_hash: str, request: Request
) -> JobStatus:
    """Accept one page's bytes for a job that is waiting for them.

    Idempotent: re-sending a page that already landed is a no-op that
    returns the current status, which is what makes a client safe to
    retry a request whose response it never saw.

    Not rate limited. A chapter is one submission and hundreds of
    uploads, so a per-request budget here would throttle the very
    clients the submission limiter already counted once.
    """
    registry: JobRegistry = request.app.state.registry
    settings = request.app.state.settings
    queue: JobQueue = request.app.state.queue

    status = await registry.fetch(job_id)
    if status is None:
        raise HTTPException(status_code=404, detail="job not found")

    pages = await _read_page_manifest(registry.storage, job_id)
    if pages is None or page_hash not in {p.hash for p in pages.pages}:
        # Deliberately 404 and not 403: the hash is the page's name, and
        # a name this chapter does not use simply is not there.
        raise HTTPException(status_code=404, detail="page not part of this chapter")

    if status.state is not JobState.downloading:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "not_accepting_pages",
                "message": (
                    "This chapter is no longer collecting pages. Submit it "
                    "again to start over."
                ),
            },
        )

    body = await request.body()
    # The body-size middleware refuses an oversized upload on its
    # declared Content-Length. This catches the request that declares
    # none — the length is only knowable once the body is read, so this
    # bounds what is stored rather than what is buffered.
    if len(body) > settings.max_page_bytes:
        raise HTTPException(
            status_code=413,
            detail={"code": "request_too_large", "message": "Page too large."},
        )

    if hashlib.sha256(body).hexdigest() != page_hash:
        # The cache-poisoning defence, and the reason the hash is a path
        # segment rather than a body field: predictions are cached by
        # page hash and shared between users, so bytes stored under a
        # hash they do not have would hand somebody else's chapter an
        # answer computed from this one.
        logger.warning("chapters.hash_mismatch", job_id=job_id, page=page_hash)
        raise HTTPException(
            status_code=400,
            detail={
                "code": "hash_mismatch",
                "message": "The uploaded bytes do not match the page hash.",
            },
        )

    await asyncio.to_thread(
        registry.storage.put_bytes,
        keys.upload_key(job_id, page_hash),
        body,
        _image_type(body),
    )
    # Someone actively uploading is as present as someone reading (§4.16),
    # and a slow connection must not look like an empty room.
    registry.touch(job_id)

    if registry.record_upload(job_id, page_hash):
        logger.info("chapters.upload_complete", job_id=job_id, pages=len(pages.pages))
        status = await registry.update(
            job_id,
            state=JobState.queued,
            message="Waiting for a worker…",
        )
        await queue.put(QueuedJob(job_id=job_id))

    return status


def _invalid_page_names(names) -> list[str]:
    """Names that break the assembly contract, in submission order.

    A name must be its own basename (no separators, no ``.``/``..``) and
    unique by stem across the chapter. Mirrors the worker's checks so
    the two ends of the contract cannot drift silently apart.
    """
    bad: list[str] = []
    seen_stems: set[str] = set()
    for name in names:
        if name in {"", ".", ".."} or PurePosixPath(name).name != name:
            bad.append(name)
            continue
        stem = PurePosixPath(name).stem
        if stem in seen_stems:
            bad.append(name)
        seen_stems.add(stem)
    return bad


async def _needed_pages(
    storage: Storage, settings, job_id: str, page_hashes: list[str]
) -> list[str]:
    """The pages whose bytes the server does not already have.

    Two ways a page can be unnecessary. Its prediction may be in the
    cross-user cache, meaning this exact page has been panelled by this
    exact model for somebody — the case that makes a chapter overlapping
    an earlier release upload only its differences (§4.9). Or its bytes
    may already be uploaded against this job, which is what lets a
    client that lost its connection resume rather than start again.

    One LIST answers the second. The first needs a probe per page: the
    cache namespace holds every page anyone has ever submitted, so
    listing it is not an option.

    Duplicates collapse and order is kept. A chapter can legitimately
    repeat a page — the same blank divider twice — and the client should
    be asked for it once, in the order it will send.
    """
    uploaded = {
        key.rsplit("/", 1)[-1]
        for key in await asyncio.to_thread(
            lambda: list(storage.list_prefix(keys.upload_prefix(job_id)))
        )
    }
    wanted = list(dict.fromkeys(h for h in page_hashes if h not in uploaded))
    gate = asyncio.Semaphore(_CACHE_PROBE_CONCURRENCY)

    async def _is_cached(page_hash: str) -> bool:
        key = keys.pred_cache_key(
            settings.detector, settings.model_revision, page_hash
        )
        async with gate:
            return await asyncio.to_thread(storage.exists, key)

    cached = await asyncio.gather(*(_is_cached(h) for h in wanted))
    return [h for h, hit in zip(wanted, cached, strict=True) if not hit]


async def _read_page_manifest(storage: Storage, job_id: str) -> PageManifest | None:
    """The submitted page list, or ``None`` for a job that has none.

    Pre-pivot jobs have none: they were built from a scraped URL and
    never declared their pages. Nothing can be uploaded to one, which is
    the right answer.
    """
    try:
        raw = await asyncio.to_thread(
            storage.get_bytes, keys.pages_manifest_key(job_id)
        )
    except KeyError:
        return None
    return PageManifest.model_validate_json(raw)


def _image_type(data: bytes) -> str:
    """Content type read from the bytes, not from what the client said.

    The body is stored under a key derived from its own hash and served
    back later, so the only answer worth recording is the one the bytes
    themselves give. Anything unrecognised stays
    ``application/octet-stream`` rather than being guessed into a type a
    browser would then execute.
    """
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    return "application/octet-stream"


async def _is_reusable(registry: JobRegistry, status: JobStatus) -> bool:
    """Whether a cached job should be returned instead of rebuilding.

    Two cases are not reusable:

    * ``ready`` with no manifest — the artifacts were swept or deleted,
      so returning it sends the reader to a chapter that cannot load.
      One HEAD per cache hit, far cheaper than that outcome.
    * a failure in ``RETRYABLE_ERROR_CODES`` — the job never reached a
      verdict. Its worker died mid-run (``interrupted``), or it was
      skipped at claim because nobody was waiting for it, or its
      submitter stopped uploading part-way (both ``abandoned``). §4.9
      refuses to auto-retry failures so that a genuine one isn't blindly
      re-run, but that reasoning does not apply when nothing was ever
      decided. Without this, a chapter stranded by a redeploy — or one
      whose upload was interrupted — stays permanently unreadable, since
      the error card offers no retry either.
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
    return await asyncio.to_thread(registry.storage.exists, keys.manifest_key(job_id))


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


@router.get("/chapters/{job_id}/pages/{page_hash}")
async def get_page_image(job_id: str, page_hash: str, request: Request):
    # The parameter is named page_hash only because OpenAPI forbids two
    # operations on one path template with differently named parameters,
    # and the PUT above owns the honest name. Here it is a legacy page
    # FILENAME (001.webp): this route serves pre-pivot jobs, the only
    # ones with images in the bucket (§4.8).
    filename = page_hash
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
