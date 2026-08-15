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
reader as the rest arrive. A manifest naming every page (pending ones
included) goes up as soon as the download finishes, which is what lets
the reader show the real chapter length and a placeholder per page from
the very first fetch. See :func:`svr.reader.manifest.build_manifest`.

**Scratch vs storage.** ``svr.download`` and the detectors work in real
files, so each job gets a local scratch directory. Scratch is disposable
— every durable artifact is uploaded to
:class:`~svr_api.storage.Storage` as its stage completes, and the
directory is removed afterwards. Nothing downstream reads scratch.

Concurrency is bounded by the caller (:mod:`svr_worker.main`), not here.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import traceback
from pathlib import Path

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
from svr.download import mangakatana as mk
from svr.reader.manifest import PAGE_SUFFIXES
from svr_worker.client import ApiClient

logger = logging.getLogger(__name__)


async def run_job(
    *,
    job_id: str,
    source_url: str,
    client: ApiClient,
    storage: Storage,
    predictor: Predictor,
    scratch_root: Path,
    batch_size: int,
) -> None:
    """Run the full pipeline for one job.

    On any typed :class:`mk.MangaKatanaError`, reports ``failed`` with
    the matching error code. On anything unexpected, reports
    ``failed(internal)`` and uploads the traceback to the job's
    ``error.log``.

    Never raises — the caller is a supervision loop that must keep
    claiming work regardless of how one job ended.
    """
    scratch = scratch_root / job_id

    try:
        await _do_download(job_id, source_url, scratch, client, storage)
        # Publish before a single page is detected: an all-pending
        # manifest is what tells the reader how long the chapter is and
        # where each placeholder goes.
        await asyncio.to_thread(_publish_manifest, job_id, scratch, storage, batch_size)
        await _do_detect(job_id, scratch, client, storage, predictor, batch_size)

        await client.report(
            job_id,
            JobStatusUpdate(state=JobState.ready, message="Ready!", progress=None),
            terminal=True,
        )

    except mk.InvalidUrlError as e:
        await _fail(client, storage, job_id, "invalid_url", str(e), e)
    except mk.SourceUnreachableError as e:
        await _fail(client, storage, job_id, "source_unreachable", str(e), e)
    except mk.ChapterNotFoundError as e:
        await _fail(client, storage, job_id, "chapter_not_found", str(e), e)
    except mk.DownloadFailedError as e:
        await _fail(client, storage, job_id, "download_failed", str(e), e)
    except Exception as e:
        logger.exception("pipeline.crash job_id=%s", job_id)
        await _fail(
            client, storage, job_id, "internal", "Unexpected error — see error.log.", e
        )
    finally:
        # Scratch is disposable; durable artifacts are already uploaded.
        # Never let cleanup mask the real outcome.
        try:
            await asyncio.to_thread(shutil.rmtree, scratch, True)
        except Exception:  # pragma: no cover — best-effort
            logger.warning("pipeline.scratch_cleanup_failed job_id=%s", job_id)


# ── Stage helpers ────────────────────────────────────────────────────────


async def _do_download(
    job_id: str,
    source_url: str,
    scratch: Path,
    client: ApiClient,
    storage: Storage,
) -> None:
    await client.report(
        job_id,
        JobStatusUpdate(
            state=JobState.downloading,
            message="Fetching chapter from MangaKatana…",
            progress=None,
        ),
    )

    loop = asyncio.get_running_loop()

    def _on_page(i: int, total: int) -> None:
        # Called from the download worker thread. Marshall the async
        # report onto the worker's loop; block until it lands so we
        # don't build an unbounded backlog of in-flight requests.
        fut = asyncio.run_coroutine_threadsafe(
            client.report(
                job_id,
                JobStatusUpdate(
                    message=f"Downloading page {i} of {total}…",
                    progress=JobProgress(current=i, total=total),
                ),
            ),
            loop=loop,
        )
        fut.result()

    pages_dir = scratch / "pages"
    meta = await asyncio.to_thread(
        mk.download_chapter,
        source_url,
        pages_dir,
        on_progress=_on_page,
    )

    await asyncio.to_thread(_upload_dir, storage, pages_dir, keys.pages_prefix(job_id))

    await client.report(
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


async def _do_detect(
    job_id: str,
    scratch: Path,
    client: ApiClient,
    storage: Storage,
    predictor: Predictor,
    batch_size: int,
) -> None:
    """Detect page batches, republishing the manifest after each one.

    Each batch is a self-contained unit of readable progress: predict →
    upload its predictions → rebuild and upload the manifest → report.
    The manifest upload is what makes the batch visible to a reader, so
    it happens before the status report rather than after — a client told
    "batch 2 is done" must never race ahead of the artifact that says so.
    """
    pages_dir = scratch / "pages"
    preds_dir = scratch / "preds"
    preds_dir.mkdir(parents=True, exist_ok=True)
    pages = _collect_pages(pages_dir)
    batches = [pages[i : i + batch_size] for i in range(0, len(pages), batch_size)]

    await client.report(
        job_id,
        JobStatusUpdate(
            state=JobState.detecting,
            message=f"Detecting panels and speech balloons across {len(pages)} pages…",
            progress=JobProgress(current=0, total=len(pages)),
            batches=JobProgress(current=0, total=len(batches)),
        ),
    )

    loop = asyncio.get_running_loop()
    done_pages = 0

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

    for n, batch in enumerate(batches, start=1):
        await asyncio.to_thread(_run_batch, batch)
        done_pages += len(batch)
        await asyncio.to_thread(_publish_manifest, job_id, scratch, storage, batch_size)
        await client.report(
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
    # Any detector crash propagates to the general Exception handler in
    # run_job (→ error code "internal"). The dedicated "detect_failed"
    # code stays reserved for future finer-grained classification.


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


def _upload_dir(storage: Storage, local_dir: Path, key_prefix: str) -> None:
    """Blocking upload of every file in ``local_dir`` (non-recursive)."""
    for path in sorted(local_dir.iterdir()):
        if path.is_file():
            storage.put_file(f"{key_prefix}{path.name}", path)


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
        logger.warning("pipeline.error_log_upload_failed job_id=%s", job_id)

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
