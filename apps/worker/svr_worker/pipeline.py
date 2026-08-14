"""Pipeline execution: download → detect → build manifest.

Moved out of the API in the worker split. The stages are unchanged; what
changed is where progress goes — updates are pushed to the API over
:class:`~svr_worker.client.ApiClient` instead of mutating a registry in
the same process. The API applies them through the same
``registry.update`` as before, so persistence, throttling, and SSE
fan-out behave identically.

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
        await _do_detect(job_id, scratch, client, storage, predictor)
        await _do_manifest(job_id, scratch, storage)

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
) -> None:
    pages_dir = scratch / "pages"
    preds_dir = scratch / "preds"
    pages = _collect_pages(pages_dir)

    await client.report(
        job_id,
        JobStatusUpdate(
            state=JobState.detecting,
            message=f"Detecting panels and speech balloons across {len(pages)} pages…",
            progress=JobProgress(current=0, total=len(pages)),
        ),
    )

    loop = asyncio.get_running_loop()

    def _on_page(done: int, total: int) -> None:
        # Same marshalling as the download stage: the detector calls this
        # from the worker thread, so hop back onto the loop and block
        # until it lands rather than queueing unbounded requests.
        #
        # This is not only cosmetic. Detection is by far the longest
        # phase, and without a heartbeat a job that is working looks
        # exactly like one whose worker died — which is what makes
        # orphaned jobs undetectable.
        fut = asyncio.run_coroutine_threadsafe(
            client.report(
                job_id,
                JobStatusUpdate(
                    message=f"Detecting page {done} of {total}…",
                    progress=JobProgress(current=done, total=total),
                ),
            ),
            loop=loop,
        )
        fut.result()

    def _run() -> None:
        from svr.detect.io import write_predictions

        anns = predictor.predict_pages(pages, on_progress=_on_page)
        write_predictions(anns, preds_dir)
        _upload_dir(storage, preds_dir, keys.preds_prefix(job_id))

    await asyncio.to_thread(_run)
    # Any detector crash propagates to the general Exception handler in
    # run_job (→ error code "internal"). The dedicated "detect_failed"
    # code stays reserved for future finer-grained classification.


async def _do_manifest(job_id: str, scratch: Path, storage: Storage) -> None:
    def _run() -> None:
        from svr.reader.manifest import build_manifest, write_manifest

        manifest = build_manifest(
            pred_dir=scratch / "preds",
            pages_dir=scratch / "pages",
            pages_base="pages",
        )
        path = write_manifest(manifest, scratch / "manifest.json")
        storage.put_file(keys.manifest_key(job_id), path, "application/json")

    await asyncio.to_thread(_run)


# ── internals ────────────────────────────────────────────────────────────


_PAGE_SUFFIXES = frozenset({".webp", ".jpg", ".jpeg", ".png"})


def _collect_pages(pages_dir: Path) -> list[Path]:
    return sorted(
        p
        for p in pages_dir.iterdir()
        if p.is_file() and p.suffix.lower() in _PAGE_SUFFIXES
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
