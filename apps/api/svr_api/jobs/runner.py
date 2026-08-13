"""Pipeline orchestration (§4.5): download → detect → build manifest.

The whole pipeline is protected by a single-slot semaphore — only one
job runs at a time (see §4 non-goals). Concurrent submissions sit in
``queued`` state and the SSE stream shows "Waiting for the previous
chapter to finish…".

All blocking work (network I/O, PyTorch inference, filesystem writes,
uploads) runs on ``asyncio.to_thread`` so the event loop stays
responsive to other API traffic (SSE writes, status polls).

**Scratch vs storage.** ``svr.download`` and the detectors work in real
files, so each job gets a local scratch directory to run in. Scratch is
disposable — every durable artifact is uploaded to
:class:`~svr_api.storage.Storage` as its stage completes, and the
directory is removed afterwards. Nothing downstream (the manifest
endpoint, the page endpoint, a restarted process) reads scratch.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import traceback
from pathlib import Path

from svr.detect.base import Predictor
from svr.download import mangakatana as mk
from svr_api.jobs import keys
from svr_api.jobs.registry import JobRegistry
from svr_api.schemas import (
    ChapterMeta,
    JobError,
    JobProgress,
    JobState,
)
from svr_api.storage import Storage

logger = logging.getLogger(__name__)

# Single-slot semaphore serializing pipeline execution across all jobs.
# Module-scoped so a runner-per-request never accidentally opens a second
# slot. Reset in tests via `_pipeline_slot = asyncio.Semaphore(1)`.
_pipeline_slot: asyncio.Semaphore | None = None


def _get_slot() -> asyncio.Semaphore:
    global _pipeline_slot
    if _pipeline_slot is None:
        _pipeline_slot = asyncio.Semaphore(1)
    return _pipeline_slot


async def run_pipeline(
    *,
    job_id: str,
    source_url: str,
    registry: JobRegistry,
    predictor: Predictor,
    scratch_root: Path,
) -> None:
    """Run the full pipeline for a single job.

    On any typed :class:`mk.MangaKatanaError`, transitions to
    ``failed`` with the matching error code. On any unexpected exception,
    transitions to ``failed(internal)`` and writes the full traceback
    to the job's ``error.log``.

    Never raises — the caller (typically ``asyncio.create_task``) has
    no one to catch for it.
    """
    scratch = scratch_root / job_id
    storage = registry.storage
    loop = asyncio.get_running_loop()
    slot = _get_slot()

    try:
        # If the slot is busy, tell the user *why* we're still queued.
        if slot.locked():
            await registry.update(
                job_id,
                message="Waiting for the previous chapter to finish…",
            )

        async with slot:
            await _do_download(job_id, source_url, scratch, registry, storage, loop)
            await _do_detect(job_id, scratch, registry, storage, predictor)
            await _do_manifest(job_id, scratch, registry, storage)

            await registry.update(
                job_id,
                state=JobState.ready,
                message="Ready!",
                progress=None,
            )

    except mk.InvalidUrlError as e:
        # Should have been caught at the endpoint layer, but belt+braces.
        await _fail(registry, job_id, "invalid_url", str(e), e)
    except mk.SourceUnreachableError as e:
        await _fail(registry, job_id, "source_unreachable", str(e), e)
    except mk.ChapterNotFoundError as e:
        await _fail(registry, job_id, "chapter_not_found", str(e), e)
    except mk.DownloadFailedError as e:
        await _fail(registry, job_id, "download_failed", str(e), e)
    except Exception as e:
        logger.exception("pipeline.crash job_id=%s", job_id)
        await _fail(
            registry, job_id, "internal", "Unexpected error — see error.log.", e
        )
    finally:
        # Scratch is disposable; a failed job's durable artifacts (status,
        # error.log) are already in storage. Never let cleanup mask the
        # real outcome.
        try:
            await asyncio.to_thread(shutil.rmtree, scratch, True)
        except Exception:  # pragma: no cover — best-effort
            logger.warning("pipeline.scratch_cleanup_failed job_id=%s", job_id)


# ── Stage helpers ────────────────────────────────────────────────────────


async def _do_download(
    job_id: str,
    source_url: str,
    scratch: Path,
    registry: JobRegistry,
    storage: Storage,
    loop: asyncio.AbstractEventLoop,
) -> None:
    await registry.update(
        job_id,
        state=JobState.downloading,
        message="Fetching chapter from MangaKatana…",
        progress=None,
    )

    def _on_page(i: int, total: int) -> None:
        # Called from the download worker thread. Marshall the async
        # update onto the API loop; block the worker until it lands so
        # we don't build an unbounded backlog and so exceptions surface.
        fut = asyncio.run_coroutine_threadsafe(
            registry.update(
                job_id,
                message=f"Downloading page {i} of {total}…",
                progress=JobProgress(current=i, total=total),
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

    await asyncio.to_thread(
        _upload_dir, storage, pages_dir, keys.pages_prefix(job_id)
    )

    await registry.update(
        job_id,
        chapter=ChapterMeta(
            series=meta.series,
            chapter=meta.chapter,
            title=meta.title,
            page_count=meta.page_count,
        ),
        progress=None,
    )


async def _do_detect(
    job_id: str,
    scratch: Path,
    registry: JobRegistry,
    storage: Storage,
    predictor: Predictor,
) -> None:
    pages_dir = scratch / "pages"
    preds_dir = scratch / "preds"
    pages = _collect_pages(pages_dir)

    await registry.update(
        job_id,
        state=JobState.detecting,
        message=(
            f"Detecting panels and speech balloons across {len(pages)} pages…"
        ),
        progress=None,
    )

    def _run() -> None:
        from svr.detect.io import write_predictions

        anns = predictor.predict_pages(pages)
        write_predictions(anns, preds_dir)
        _upload_dir(storage, preds_dir, keys.preds_prefix(job_id))

    await asyncio.to_thread(_run)
    # Any detector crash propagates to the general Exception handler in
    # run_pipeline (→ error code "internal"). The dedicated
    # "detect_failed" code stays reserved for future finer-grained
    # classification.


async def _do_manifest(
    job_id: str,
    scratch: Path,
    registry: JobRegistry,
    storage: Storage,
) -> None:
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
    registry: JobRegistry, job_id: str, code: str, message: str, exc: BaseException
) -> None:
    await registry.update(
        job_id,
        state=JobState.failed,
        message=message,
        error=JobError(code=code, message=message),  # type: ignore[arg-type]
        progress=None,
    )
    trace = "".join(traceback.format_exception(exc))
    await registry.write_error_log(job_id, trace)
