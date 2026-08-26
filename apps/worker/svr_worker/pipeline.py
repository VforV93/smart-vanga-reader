"""Pipeline execution: download → detect in batches → publish manifest.

Moved out of the API in the worker split. Updates are pushed to the API
over :class:`~svr_worker.client.ApiClient` instead of mutating a registry
in the same process; the API applies them through the same
``registry.update``, so persistence, throttling, and SSE fan-out behave
identically.

**Why detection is batched.** The download is quick and whole-chapter —
a reader can't start without the images anyway. Detection is the long
pole, and it used to be one opaque block: nothing was readable until the
last page was panelled. Now pages are detected ``detect_batch_size`` at a
time and the manifest is republished after each batch, so the chapter
becomes openable once the *first* batch lands and fills in underneath the
reader as the rest arrive. Every manifest names every page — the ones not
yet detected are marked pending — so the reader knows the chapter's real
length and holds a placeholder per page from its very first fetch. See
:func:`svr.reader.manifest.build_manifest`.

**Scratch vs storage.** ``svr.download`` and the detectors work in real
files, so each job gets a local scratch directory. Scratch is disposable
— every durable artifact is uploaded to
:class:`~svr_api.storage.Storage` as its stage completes, and the
directory is removed afterwards. Nothing downstream reads scratch.

**What waits on what.** Detection reads pages from scratch, never from
storage, so pushing the page images up is not on the path to starting
it. The upload runs as a background task alongside detection, and is
awaited just before the *first* manifest is published — that manifest is
what makes the chapter openable, and a reader that opens it asks for page
images at once. (It cannot wait until ``ready``: since detection became
batched, the manifest endpoint gates on publication, not on state, so
``ready`` is long after the first client can request a page.) That still
hides the upload behind batch 1's detection, which on a CPU worker is
tens of seconds — enough for any chapter.

**Where a run can be cut short.** A chapter costs minutes of a CPU
worker, and the reader who asked for it may well have closed it. The API
answers every status report with the job's current state, so the two
stage boundaries — after the download, and after each detection batch —
check that answer and unwind via
:class:`~svr_worker.client.JobAbandonedError` if the job has been
dropped. Granularity is therefore one batch, and the check costs nothing
extra on the wire. The per-page heartbeats deliberately ignore their
answer: those fire from a detector thread, and raising there would
propagate into model code mid-forward-pass.

Job concurrency is bounded by the caller (:mod:`svr_worker.main`); the
per-stage fan-out here is bounded per job.
"""

from __future__ import annotations

import asyncio
import contextlib
import shutil
import traceback
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath

import structlog
from svr_api import catalog
from svr_api.jobs import keys
from svr_api.schemas import (
    ChapterMeta,
    JobError,
    JobProgress,
    JobState,
    JobStatusUpdate,
)
from svr_api.storage import Storage

from svr.detect.base import Predictor
from svr.download import base as source
from svr.download import mangakatana, mangaplus
from svr.reader.manifest import PAGE_SUFFIXES
from svr_worker.client import (
    ApiClient,
    JobAbandonedError,
    JobHandedOffError,
    raise_for_directive,
)

logger = structlog.get_logger(__name__)

# What every connector's entry point looks like, as far as this module
# cares: (url, out_dir, *, concurrency, on_progress) -> ChapterMeta.
Downloader = Callable[..., source.ChapterMeta]


async def run_job(
    *,
    job_id: str,
    source_url: str,
    client: ApiClient,
    storage: Storage,
    predictor: Predictor,
    scratch_root: Path,
    batch_size: int,
    download_concurrency: int = 6,
    resume: bool = False,
) -> None:
    """Run the full pipeline for one job.

    ``resume`` marks a continuation: the chapter is already downloaded
    and openable, so the source is not touched again and the working
    directory is rebuilt from storage instead. Which batches are already
    done is derived from the predictions that come back with it, so a
    continuation needs no cursor of its own and is safe to run more than
    once.

    On any typed :class:`svr.download.base.SourceError`, reports
    ``failed`` with the matching error code. On anything unexpected,
    reports ``failed(internal)`` and uploads the traceback to the job's
    ``error.log``.

    Never raises — the caller is a supervision loop that must keep
    claiming work regardless of how one job ended.
    """
    scratch = scratch_root / job_id
    pages_upload: asyncio.Task[None] | None = None

    try:
        if resume:
            await _restore_scratch(job_id, scratch, client, storage)
        else:
            pages_upload = await _do_download(
                job_id, source_url, scratch, client, storage, download_concurrency
            )
        await _do_detect(
            job_id, scratch, client, storage, predictor, batch_size, pages_upload
        )

        # Normally already awaited inside _do_detect, before the first
        # manifest was published. Repeated here for the chapter that has
        # no pages to detect, where that never happened — and because
        # this is where a failed upload has to surface either way. A
        # continuation has no upload of its own: its pages went up during
        # the run that downloaded them.
        if pages_upload is not None:
            await pages_upload

        await client.report(
            job_id,
            JobStatusUpdate(state=JobState.ready, message="Ready!", progress=None),
            terminal=True,
        )

    except JobAbandonedError:
        # Not a failure, and nothing to report: the API set the terminal
        # state itself, which is how we found out. Saying anything more
        # would only mutate a job nobody is waiting for. The `finally`
        # below still drains the upload and clears scratch.
        logger.info("pipeline.abandoned", job_id=job_id)

    except JobHandedOffError:
        # Also not a failure. The chapter is openable and someone else's
        # is not, so the rest of it is queued for whoever is free next.
        # The manifest published for the last completed batch stands, and
        # every prediction behind it is already in storage — which is
        # what lets the continuation pick up where this left off.
        logger.info("pipeline.handed_off", job_id=job_id)

    except source.InvalidUrlError as e:
        await _fail(client, storage, job_id, "invalid_url", str(e), e)
    except source.SourceUnreachableError as e:
        await _fail(client, storage, job_id, "source_unreachable", str(e), e)
    except source.ChapterNotFoundError as e:
        await _fail(client, storage, job_id, "chapter_not_found", str(e), e)
    except source.DownloadFailedError as e:
        await _fail(client, storage, job_id, "download_failed", str(e), e)
    except source.SourceError as e:
        # A typed connector failure that isn't one of the four above.
        # Without this it would fall through to `internal` and be
        # reported as "Unexpected error" — which is how a chapter the
        # source simply refuses to serve ended up looking like a crash.
        logger.warning("pipeline.source_error", job_id=job_id, error=str(e))
        await _fail(client, storage, job_id, "chapter_not_found", str(e), e)
    except Exception as e:
        logger.exception("pipeline.crash", job_id=job_id)
        await _fail(
            client, storage, job_id, "internal", "Unexpected error — see error.log.", e
        )
    finally:
        # On the failure paths the upload may still be reading files out
        # of scratch. Let it finish rather than cancelling it — the work
        # is bounded, and deleting the directory underneath a live
        # uploader turns one clear failure into two confusing ones. Its
        # exception, if any, is moot: the job's outcome is already set.
        if pages_upload is not None:
            with contextlib.suppress(Exception):
                await pages_upload

        # Scratch is disposable; durable artifacts are already uploaded.
        # Never let cleanup mask the real outcome.
        try:
            await asyncio.to_thread(shutil.rmtree, scratch, True)
        except Exception:  # pragma: no cover — best-effort
            logger.warning("pipeline.scratch_cleanup_failed", job_id=job_id)


# ── Stage helpers ────────────────────────────────────────────────────────


async def _fetch_from_catalog(
    source_url: str,
    pages_dir: Path,
    storage: Storage,
    client: ApiClient,
    job_id: str,
) -> ChapterMeta | None:
    """Unpack the chapter from the pre-built catalog, if it is there.

    Only MangaPlus viewer URLs are catalogued; anything else (a legacy
    MangaKatana URL) returns ``None`` and takes the network path. A
    catalog miss is the normal case for an uncatalogued chapter and is
    silent — the fallback download handles it.

    Returns the connector's own :class:`ChapterMeta` on a hit so the
    caller cannot tell the pages came from the catalog rather than the
    source, or ``None`` to signal "not catalogued, fetch it".
    """
    try:
        chapter_id = mangaplus.parse_viewer_url(source_url)
    except source.InvalidUrlError:
        return None

    meta = await asyncio.to_thread(
        catalog.fetch_chapter, storage, chapter_id, pages_dir
    )
    if meta is None:
        return None

    logger.info("pipeline.catalog_hit", job_id=job_id, chapter_id=chapter_id)
    await client.report(
        job_id,
        JobStatusUpdate(message="Loading chapter from catalog…", progress=None),
    )
    return meta


def _downloader_for(source_url: str) -> Downloader:
    """Pick the connector that owns this URL.

    Dispatch is by *recognition*, not by a host table: each connector
    already decides what it accepts in its own URL parser, and duplicating
    that here is how the two drift apart. MangaPlus is tried first because
    it is the browsable default; anything it disowns goes to MangaKatana,
    whose parser rejects a URL that is neither — and that rejection is the
    ``invalid_url`` the caller reports, raised from the connector rather
    than invented here.

    The two ``download_chapter`` functions take the same arguments by
    design, so the caller does not branch on which one it got.
    """
    try:
        mangaplus.parse_viewer_url(source_url)
    except source.InvalidUrlError:
        return mangakatana.download_chapter
    return mangaplus.download_chapter


async def _do_download(
    job_id: str,
    source_url: str,
    scratch: Path,
    client: ApiClient,
    storage: Storage,
    concurrency: int,
) -> asyncio.Task[None]:
    """Fetch the chapter, then hand back the page upload as a task.

    Returning the upload instead of awaiting it is what lets detection
    start the moment the bytes are on local disk. The caller owns the
    task and must await it before reporting ``ready``.
    """
    await client.report(
        job_id,
        JobStatusUpdate(
            state=JobState.downloading,
            message="Fetching chapter…",
            progress=None,
        ),
    )

    loop = asyncio.get_running_loop()

    def _on_page(done: int, total: int) -> None:
        # Called from a download worker thread. Marshall the async
        # report onto the worker's loop; block until it lands so we
        # don't build an unbounded backlog of in-flight requests.
        #
        # `done` is a completed-page count, not an index — pages are
        # fetched concurrently and finish out of order.
        fut = asyncio.run_coroutine_threadsafe(
            client.report(
                job_id,
                JobStatusUpdate(
                    message=f"Downloading page {done} of {total}…",
                    progress=JobProgress(current=done, total=total),
                ),
            ),
            loop=loop,
        )
        fut.result()

    pages_dir = scratch / "pages"
    meta = await _fetch_from_catalog(source_url, pages_dir, storage, client, job_id)
    if meta is None:
        meta = await asyncio.to_thread(
            _downloader_for(source_url),
            source_url,
            pages_dir,
            concurrency=concurrency,
            on_progress=_on_page,
        )

    directive = await client.report(
        job_id,
        JobStatusUpdate(
            chapter=ChapterMeta(
                series=meta.series,
                chapter=meta.chapter,
                title=meta.title,
                page_count=meta.page_count,
            ),
            progress=None,
        ),
    )
    # First preemption point, and the most valuable one: detection is the
    # long pole, so a reader who left during the download saves the whole
    # of it. Checked before the upload task exists, so nothing is stranded.
    raise_for_directive(directive, job_id)

    # Started last, with nothing between it and the return: anything that
    # raised in between would strand a live task the caller never got a
    # handle to, and scratch would be deleted out from under it.
    return asyncio.create_task(
        asyncio.to_thread(_upload_dir, storage, pages_dir, keys.pages_prefix(job_id))
    )


async def _do_detect(
    job_id: str,
    scratch: Path,
    client: ApiClient,
    storage: Storage,
    predictor: Predictor,
    batch_size: int,
    pages_upload: asyncio.Task[None] | None = None,
) -> None:
    """Detect page batches, republishing the manifest after each one.

    Each batch is a self-contained unit of readable progress: predict →
    upload its predictions → rebuild and upload the manifest → report.
    The manifest upload is what makes the batch visible to a reader, so
    it happens before the status report rather than after — a client told
    "batch 2 is done" must never race ahead of the artifact that says so.

    ``pages_upload`` is the in-flight page-image upload handed over by
    :func:`_do_download`. Publishing the first manifest is what makes the
    chapter openable, and a reader that opens it asks for page images
    immediately — so that upload is awaited *here*, before the first
    publish, rather than before ``ready``. Waiting this late (instead of
    at the end of the download stage) is what keeps it overlapped with
    batch 1's detection.
    """
    pages_dir = scratch / "pages"
    preds_dir = scratch / "preds"
    preds_dir.mkdir(parents=True, exist_ok=True)
    pages = _collect_pages(pages_dir)
    batches = [pages[i : i + batch_size] for i in range(0, len(pages), batch_size)]

    # Batches are completed in order and their predictions are uploaded
    # before the batch is announced, so what is already on disk is a
    # prefix. Counting it is the whole of a continuation's resume state:
    # no cursor to carry, and re-running one is harmless.
    first_todo = _completed_batches(batches, preds_dir)
    done_pages = sum(len(b) for b in batches[:first_todo])

    await client.report(
        job_id,
        JobStatusUpdate(
            state=JobState.detecting,
            message=f"Detecting panels and speech balloons across {len(pages)} pages…",
            # Reported as the real starting point, not zero. A resumed
            # chapter that announced 0/8 would walk the reader's batch bar
            # backwards every time it changed hands.
            progress=JobProgress(current=done_pages, total=len(pages)),
            batches=JobProgress(current=first_todo, total=len(batches)),
        ),
    )

    loop = asyncio.get_running_loop()

    def _on_page(done_in_batch: int, _total_in_batch: int) -> None:
        # Same marshalling as the download stage: the detector calls this
        # from the worker thread, so hop back onto the loop and block
        # until it lands rather than queueing unbounded requests.
        #
        # This is not only cosmetic. Detection is by far the longest
        # phase, and without a heartbeat a job that is working looks
        # exactly like one whose worker died — which is what makes
        # orphaned jobs undetectable. Counts are rebased onto the whole
        # chapter, since the detector only knows about its own batch.
        current = done_pages + done_in_batch
        fut = asyncio.run_coroutine_threadsafe(
            client.report(
                job_id,
                JobStatusUpdate(
                    message=f"Detecting page {current} of {len(pages)}…",
                    progress=JobProgress(current=current, total=len(pages)),
                ),
            ),
            loop=loop,
        )
        fut.result()

    def _run_batch(batch: list[Path]) -> None:
        from svr.detect.io import write_predictions

        anns = predictor.predict_pages(batch, on_progress=_on_page)
        written = write_predictions(anns, preds_dir)
        for path in written:
            storage.put_file(f"{keys.preds_prefix(job_id)}{path.name}", path)

    for n, batch in enumerate(batches[first_todo:], start=first_todo + 1):
        await asyncio.to_thread(_run_batch, batch)
        done_pages += len(batch)
        if n == 1 and pages_upload is not None:
            # The manifest about to go up is the first one a client can
            # fetch, and fetching it is immediately followed by requests
            # for page images. Those 404 unless the pages are already in
            # storage — the manifest endpoint no longer gates on `ready`.
            await pages_upload
        await asyncio.to_thread(_publish_manifest, job_id, scratch, storage, batch_size)
        directive = await client.report(
            job_id,
            JobStatusUpdate(
                message=(
                    f"Panelled {done_pages} of {len(pages)} pages "
                    f"— batch {n} of {len(batches)}."
                ),
                progress=JobProgress(current=done_pages, total=len(pages)),
                batches=JobProgress(current=n, total=len(batches)),
            ),
        )
        # Checked after the manifest is published, not before: if this is
        # the last batch a reader ever sees — dropped, or handed to
        # another worker — it should still be the batch they were told
        # about.
        raise_for_directive(directive, job_id)
    # Any detector crash propagates to the general Exception handler in
    # run_job (→ error code "internal"). The dedicated "detect_failed"
    # code stays reserved for future finer-grained classification.


async def _restore_scratch(
    job_id: str, scratch: Path, client: ApiClient, storage: Storage
) -> None:
    """Rebuild a continuation's working directory from storage.

    The chapter was downloaded by some earlier run, possibly on another
    worker, so nothing local can be assumed. Both directories come back:

    * ``pages``, because the detector reads real files;
    * ``preds``, because :func:`_publish_manifest` rebuilds the manifest
      from whatever is on disk. Restoring pages alone would republish
      every earlier batch as pending and walk the reader back to the
      start of the chapter they are in the middle of.

    Re-fetching rather than keeping scratch alive across the hand-off is
    what lets any worker take any continuation. The pages are already in
    the same region as the worker, so it costs seconds against a batch
    that costs tens of them.
    """
    await client.report(
        job_id, JobStatusUpdate(message="Picking the chapter back up…", progress=None)
    )
    for prefix, dest in (
        (keys.pages_prefix(job_id), scratch / "pages"),
        (keys.preds_prefix(job_id), scratch / "preds"),
    ):
        await asyncio.to_thread(_download_prefix, storage, prefix, dest)


def _completed_batches(batches: list[list[Path]], preds_dir: Path) -> int:
    """How many leading batches already have all their predictions.

    Batches run in order and a batch's predictions are uploaded before it
    is announced, so what is present is a prefix and counting it is
    enough to resume. Stops at the first incomplete batch rather than
    counting them all: a half-written batch must be redone whole, or the
    pages it never reached would stay pending forever.
    """
    for n, batch in enumerate(batches):
        if not all((preds_dir / f"{page.stem}.json").is_file() for page in batch):
            return n
    return len(batches)


def _publish_manifest(
    job_id: str, scratch: Path, storage: Storage, batch_size: int
) -> None:
    """Rebuild the manifest from whatever has been detected and upload it.

    Blocking; call via ``asyncio.to_thread``. Rebuilt from scratch each
    time rather than patched, so the filler-page heuristic and reading
    order are always derived from the full set of predictions on hand.
    """
    from svr.reader.manifest import build_manifest, write_manifest

    manifest = build_manifest(
        pred_dir=scratch / "preds",
        pages_dir=scratch / "pages",
        pages_base="pages",
        batch_size=batch_size,
    )
    path = write_manifest(manifest, scratch / "manifest.json")
    storage.put_file(keys.manifest_key(job_id), path, "application/json")


# ── internals ────────────────────────────────────────────────────────────


def _collect_pages(pages_dir: Path) -> list[Path]:
    """Chapter pages in reading order.

    Must agree with the page list ``build_manifest`` derives from the
    same directory, or a page would be detected but never appear in the
    manifest (or worse, stay pending forever) — hence the shared
    ``PAGE_SUFFIXES``.
    """
    return sorted(
        p
        for p in pages_dir.iterdir()
        if p.is_file() and p.suffix.lower() in PAGE_SUFFIXES
    )


_UPLOAD_CONCURRENCY = 8


def _upload_dir(storage: Storage, local_dir: Path, key_prefix: str) -> None:
    """Blocking upload of every file in ``local_dir`` (non-recursive).

    Uploads run several at a time: each one is round-trip bound, and
    both backends are safe for concurrent writes to distinct keys — a
    boto3 client is thread-safe, and ``LocalStorage`` stages every write
    through its own per-key temp file.

    Returns only once every file has landed, so callers can still treat
    this as "the directory is now durable".
    """
    files = [p for p in sorted(local_dir.iterdir()) if p.is_file()]
    if not files:
        return

    with ThreadPoolExecutor(
        max_workers=min(_UPLOAD_CONCURRENCY, len(files)),
        thread_name_prefix="svr-upload",
    ) as pool:
        futures = [
            pool.submit(storage.put_file, f"{key_prefix}{p.name}", p) for p in files
        ]
        try:
            for fut in futures:
                fut.result()
        finally:
            for fut in futures:
                fut.cancel()


def _download_prefix(storage: Storage, key_prefix: str, local_dir: Path) -> None:
    """Blocking fetch of every object under ``key_prefix`` into ``local_dir``.

    Mirrors :func:`_upload_dir`, including its concurrency: each fetch is
    round-trip bound, so running several at once is the difference
    between seconds and tens of seconds for a chapter's worth of pages.
    """
    local_dir.mkdir(parents=True, exist_ok=True)
    keys_found = [k for k in storage.list_prefix(key_prefix) if not k.endswith("/")]
    if not keys_found:
        return

    with ThreadPoolExecutor(
        max_workers=min(_UPLOAD_CONCURRENCY, len(keys_found)),
        thread_name_prefix="svr-restore",
    ) as pool:
        futures = [
            pool.submit(storage.download_to, key, local_dir / PurePosixPath(key).name)
            for key in keys_found
        ]
        try:
            for fut in futures:
                fut.result()
        finally:
            for fut in futures:
                fut.cancel()


async def _fail(
    client: ApiClient,
    storage: Storage,
    job_id: str,
    code: str,
    message: str,
    exc: BaseException,
) -> None:
    trace = "".join(traceback.format_exception(exc))
    try:
        await asyncio.to_thread(
            storage.put_bytes,
            keys.error_log_key(job_id),
            trace.encode(),
            "text/plain; charset=utf-8",
        )
    except Exception:  # pragma: no cover — the status report matters more
        logger.warning("pipeline.error_log_upload_failed", job_id=job_id)

    await client.report(
        job_id,
        JobStatusUpdate(
            state=JobState.failed,
            message=message,
            error=JobError(code=code, message=message),  # type: ignore[arg-type]
            progress=None,
        ),
        terminal=True,
    )
