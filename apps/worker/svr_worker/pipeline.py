"""Pipeline execution: assemble pages → detect in batches → publish manifest.

Moved out of the API in the worker split. Updates are pushed to the API
over :class:`~svr_worker.client.ApiClient` instead of mutating a registry
in the same process; the API applies them through the same
``registry.update``, so persistence, throttling, and SSE fan-out behave
identically.

**Assembly, not download.** The first stage fetches nothing from
anywhere. The browser sends the chapter's pages to the API, which stores
them under ``uploads/{job_id}/{page_hash}`` and records the ordered page
list as ``jobs/{job_id}/pages.json`` before the job is ever queued
(§4.9). :func:`_fetch_pages` reads that list and fills scratch from two
places: the cross-user prediction cache, for pages this model has
already panelled for somebody, and the job's own uploads for the rest. A
page answered from the cache never has its image pulled and is never
detected. A page with neither is a job that cannot run, and fails
``interrupted`` — retryable, because re-submitting the chapter asks the
client for exactly what is missing and repairs it.

**Fresh and continuation are one stage.** A continuation used to rebuild
scratch from ``jobs/{id}/pages/``; it now runs the same assembly as a
fresh job. Every prediction is written to the global cache as its batch
completes, so re-assembling a half-detected chapter finds its earlier
batches sitting there and :func:`_completed_batches` counts them exactly
as before. Storage stays the durable record and no cursor is carried.
The one exception is a chapter that predates the upload flow, which has
no page list to read — see :func:`_restore_legacy_chapter`.

**Why detection is batched.** Assembling the pages is quick and
whole-chapter — a reader can't start without them anyway. Detection is
the long pole, and it used to be one opaque block: nothing was readable
until the last page was panelled. Now pages are detected
``detect_batch_size`` at a time and the manifest is republished after
each batch, so the chapter becomes openable once the *first* batch lands
and fills in underneath the reader as the rest arrive. Every manifest
names every page — the ones not yet detected are marked pending — so the
reader knows the chapter's real length and holds a placeholder per page
from its very first fetch. See
:func:`svr.reader.manifest.build_manifest`.

**Scratch vs storage.** The detectors work in real files, so each job
gets a local scratch directory. Scratch is disposable — every durable
artifact is uploaded to :class:`~svr_api.storage.Storage` as its stage
completes, and the directory is removed afterwards. The page *images*
are not among them: the client that submitted the chapter renders it
from its own copy, so nothing fetches ``jobs/{id}/pages/`` any more and
a job created after the pivot never writes it (§4.8).

**Where a run can be cut short.** A chapter costs minutes of a CPU
worker, and the reader who asked for it may well have closed it. The API
answers every status report with the job's current state, so the stage
boundaries — the start of assembly, and after each detection batch —
check that answer and unwind via
:class:`~svr_worker.client.JobAbandonedError` if the job has been
dropped. Assembly checks on the way *in* rather than on the way out
because it now costs seconds rather than minutes: there is no point
pulling a chapter's pages down to discover afterwards that nobody wants
them. Granularity is therefore one batch, and the check costs nothing
extra on the wire. The per-page heartbeats deliberately ignore their
answer: those fire from a detector thread, and raising there would
propagate into model code mid-forward-pass.

**Who deletes the uploads.** ``uploads/{job_id}/`` holds the only copies
of the user's page bytes and exists only to be detected, so this is
where it is dropped: on ``ready``, and on a failure nobody will retry.
It is deliberately kept when the job is handed off — the continuation
still needs those pages — and when the job is dropped or interrupted,
since both are re-submittable and the re-submission's ``needed_pages``
skips whatever bytes are still there.

Job concurrency is bounded by the caller (:mod:`svr_worker.main`); the
per-stage fan-out here is bounded per job.
"""

from __future__ import annotations

import asyncio
import shutil
import traceback
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from pathlib import Path, PurePosixPath

import structlog
from svr_api.jobs import keys
from svr_api.schemas import (
    RETRYABLE_ERROR_CODES,
    ChapterMeta,
    JobError,
    JobProgress,
    JobState,
    JobStatusUpdate,
    PageManifest,
    PageRef,
)
from svr_api.storage import Storage

from svr.core.schema import load_predictions
from svr.detect.base import Predictor
from svr.detect.io import write_predictions
from svr.reader.manifest import PageSpec, build_manifest, pages_from_dir, write_manifest
from svr_worker.client import (
    ApiClient,
    JobAbandonedError,
    JobHandedOffError,
    raise_for_directive,
)

logger = structlog.get_logger(__name__)


class MissingPagesError(Exception):
    """A page has neither a cached prediction nor uploaded bytes.

    Reported as ``interrupted`` rather than as a verdict on the chapter:
    nothing was decided about it, and submitting it again re-negotiates
    the page list, asks for whatever is missing and runs it properly.
    """


@dataclass(frozen=True)
class AssembledChapter:
    """What assembly hands to detection.

    ``specs`` is the chapter's page list in reading order — the manifest
    is built from it rather than from scratch, because the pages
    answered from the prediction cache were never on disk in the first
    place. ``hash_by_stem`` maps each page's prediction filename back to
    the content hash the cross-user cache is keyed by; it is empty for a
    pre-pivot chapter, whose pages were never hashed.
    """

    label: str
    specs: list[PageSpec]
    hash_by_stem: dict[str, str]


async def run_job(
    *,
    job_id: str,
    client: ApiClient,
    storage: Storage,
    predictor: Predictor,
    scratch_root: Path,
    batch_size: int,
    detector: str,
    revision: str,
    download_concurrency: int = 6,
    resume: bool = False,
) -> None:
    """Run the full pipeline for one job.

    ``detector`` and ``revision`` name the prediction cache's namespace
    (``preds/{detector}/{revision}/{page_hash}.json``). They come from
    the settings the API shares with this process, *not* from the loaded
    model's reported revision — the API probes that namespace at submit
    time to decide which pages it needs bytes for, and a worker filling
    a different one would make every negotiation ask for everything.

    ``resume`` marks a continuation: the chapter is already openable and
    what is left is the batches after the first. It changes nothing but
    the message shown while scratch is rebuilt — which batches are
    already done is derived from the predictions that come back with the
    pages, so a continuation needs no cursor of its own and is safe to
    run more than once.

    On a chapter whose pages cannot be assembled, reports
    ``failed(interrupted)``. On anything unexpected, reports
    ``failed(internal)`` and uploads the traceback to the job's
    ``error.log``.

    Never raises — the caller is a supervision loop that must keep
    claiming work regardless of how one job ended.
    """
    scratch = scratch_root / job_id

    try:
        chapter = await _fetch_pages(
            job_id,
            scratch,
            client,
            storage,
            detector=detector,
            revision=revision,
            concurrency=download_concurrency,
            resume=resume,
        )
        await _do_detect(
            job_id,
            scratch,
            client,
            storage,
            predictor,
            batch_size,
            chapter=chapter,
            detector=detector,
            revision=revision,
        )

        await client.report(
            job_id,
            JobStatusUpdate(state=JobState.ready, message="Ready!", progress=None),
            terminal=True,
        )
        # After the report, not before: the pages are the one thing that
        # cannot be rebuilt, and a delete that fails must never be the
        # reason a finished chapter is reported as broken.
        await _drop_uploads(storage, job_id)

    except JobAbandonedError:
        # Not a failure, and nothing to report: the API set the terminal
        # state itself, which is how we found out. Saying anything more
        # would only mutate a job nobody is waiting for. The uploads stay
        # — `abandoned` is retryable, and a reader who comes back
        # re-enters through the same submission, which skips every page
        # whose bytes are still in the bucket.
        logger.info("pipeline.abandoned", job_id=job_id)

    except JobHandedOffError:
        # Also not a failure. The chapter is openable and someone else's
        # is not, so the rest of it is queued for whoever is free next.
        # The manifest published for the last completed batch stands, and
        # every prediction behind it is already in storage — which is
        # what lets the continuation pick up where this left off. Its
        # uploads have to survive with it: the pages it has not reached
        # yet exist nowhere else.
        logger.info("pipeline.handed_off", job_id=job_id)

    except MissingPagesError as e:
        logger.warning("pipeline.pages_missing", job_id=job_id, error=str(e))
        await _fail(
            client,
            storage,
            job_id,
            "interrupted",
            "Some pages are missing. Open the chapter again to finish it.",
            e,
        )
    except Exception as e:
        logger.exception("pipeline.crash", job_id=job_id)
        await _fail(
            client, storage, job_id, "internal", "Unexpected error — see error.log.", e
        )
    finally:
        # Scratch is disposable; durable artifacts are already uploaded.
        # Never let cleanup mask the real outcome.
        try:
            await asyncio.to_thread(shutil.rmtree, scratch, True)
        except Exception:  # pragma: no cover — best-effort
            logger.warning("pipeline.scratch_cleanup_failed", job_id=job_id)


# ── Stage helpers ────────────────────────────────────────────────────────


async def _fetch_pages(
    job_id: str,
    scratch: Path,
    client: ApiClient,
    storage: Storage,
    *,
    detector: str,
    revision: str,
    concurrency: int,
    resume: bool,
) -> AssembledChapter:
    """Fill scratch from the client's uploads and the prediction cache.

    ``jobs/{id}/pages.json`` is the submission as persisted, and the only
    record of the chapter's page order and filenames — uploads are keyed
    by content hash, which is orderless by construction. A job without
    one predates the upload flow and is restored the old way.
    """
    pages_dir = scratch / "pages"
    preds_dir = scratch / "preds"
    pages_dir.mkdir(parents=True, exist_ok=True)
    preds_dir.mkdir(parents=True, exist_ok=True)

    try:
        raw = await asyncio.to_thread(
            storage.get_bytes, keys.pages_manifest_key(job_id)
        )
    except KeyError:
        manifest = None
    else:
        manifest = PageManifest.model_validate_json(raw)

    directive = await client.report(
        job_id,
        JobStatusUpdate(
            message=(
                "Picking the chapter back up…"
                if resume or manifest is None
                else f"Assembling {len(manifest.pages)} pages…"
            ),
            progress=None,
        ),
    )
    raise_for_directive(directive, job_id)

    if manifest is None:
        return await _restore_legacy_chapter(job_id, scratch, storage, concurrency)

    specs = _page_specs(manifest.pages)
    await _pull_pages(
        manifest.pages,
        job_id,
        storage,
        pages_dir=pages_dir,
        preds_dir=preds_dir,
        detector=detector,
        revision=revision,
        concurrency=concurrency,
    )
    return AssembledChapter(
        label=_chapter_label(manifest.chapter),
        specs=specs,
        hash_by_stem={PurePosixPath(p.name).stem: p.hash for p in manifest.pages},
    )


async def _do_detect(
    job_id: str,
    scratch: Path,
    client: ApiClient,
    storage: Storage,
    predictor: Predictor,
    batch_size: int,
    *,
    chapter: AssembledChapter,
    detector: str,
    revision: str,
) -> None:
    """Detect page batches, republishing the manifest after each one.

    Each batch is a self-contained unit of readable progress: predict →
    upload its predictions → rebuild and upload the manifest → report.
    The manifest upload is what makes the batch visible to a reader, so
    it happens before the status report rather than after — a client told
    "batch 2 is done" must never race ahead of the artifact that says so.

    Pages whose predictions assembly already put in scratch — from the
    cross-user cache, or from an earlier run of this same chapter — are
    still part of every batch they fall in, because they are part of the
    chapter's shape and its progress counters. They are simply not
    predicted again.
    """
    pages_dir = scratch / "pages"
    preds_dir = scratch / "preds"
    preds_dir.mkdir(parents=True, exist_ok=True)
    pages = _collect_pages(pages_dir, chapter.specs)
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

    if first_todo >= len(batches):
        # Nothing to detect: every page came back from the cache, or a
        # continuation was handed a chapter that had already finished.
        # The manifest still has to be published — it is the artifact
        # that makes the chapter readable, and a `ready` job without one
        # is discarded as stale the next time anybody asks for it.
        await asyncio.to_thread(
            _publish_manifest, job_id, scratch, storage, batch_size, chapter
        )
        return

    loop = asyncio.get_running_loop()

    def _on_page(done_in_batch: int) -> None:
        # The detector calls this from the worker thread, so hop back
        # onto the loop and block until it lands rather than queueing
        # unbounded requests.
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
        todo = [p for p in batch if not (preds_dir / f"{p.stem}.json").is_file()]
        if not todo:
            return
        # Pages already answered are counted as done before the first
        # heartbeat of this batch, or the progress bar would step back
        # every time a cached page sat next to an uncached one.
        answered = len(batch) - len(todo)
        anns = predictor.predict_pages(
            todo, on_progress=lambda done, _total: _on_page(answered + done)
        )
        for path in write_predictions(anns, preds_dir):
            storage.put_file(f"{keys.preds_prefix(job_id)}{path.name}", path)
            page_hash = chapter.hash_by_stem.get(path.stem)
            if page_hash is not None:
                # The copy that outlives the job: keyed by page content,
                # so the next chapter to contain this page — anyone's —
                # skips both the upload and the detection (§4.9). Only a
                # pre-pivot chapter has no hash to file it under.
                storage.put_file(
                    keys.pred_cache_key(detector, revision, page_hash), path
                )

    for n, batch in enumerate(batches[first_todo:], start=first_todo + 1):
        await asyncio.to_thread(_run_batch, batch)
        done_pages += len(batch)
        await asyncio.to_thread(
            _publish_manifest, job_id, scratch, storage, batch_size, chapter
        )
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


async def _restore_legacy_chapter(
    job_id: str, scratch: Path, storage: Storage, concurrency: int
) -> AssembledChapter:
    """Rebuild a chapter that predates the upload flow, from ``jobs/{id}/``.

    Jobs created before 2026-08-27 have no ``pages.json``: their pages
    were fetched server-side and live under ``jobs/{id}/pages/``, which
    is where a continuation used to rebuild scratch from. Those chapters
    are still in the bucket, and a reader returning to a half-panelled
    one re-enters through the same resume path — so the old restore is
    kept, for exactly them. Both directories come back:

    * ``pages``, because the detector reads real files;
    * ``preds``, because it is the only record of which batches are
      done. The cross-user cache cannot answer for these pages: it is
      keyed by content hash and nothing ever hashed them.

    A job with neither a page list nor stored pages has nothing to run
    and fails retryably, which is also what a *fresh* job whose uploads
    were swept lands on.
    """
    for prefix, dest in (
        (keys.pages_prefix(job_id), scratch / "pages"),
        (keys.preds_prefix(job_id), scratch / "preds"),
    ):
        await asyncio.to_thread(_download_prefix, storage, prefix, dest, concurrency)

    specs = pages_from_dir(scratch / "pages")
    if not specs:
        raise MissingPagesError(
            f"job {job_id} has no page list and no stored pages"
        )
    return AssembledChapter(label="chapter", specs=specs, hash_by_stem={})


def _completed_batches(batches: list[list[Path]], preds_dir: Path) -> int:
    """How many leading batches already have all their predictions.

    Batches run in order and a batch's predictions are uploaded before it
    is announced, so what is present is a prefix and counting it is
    enough to resume. Cache hits count the same way, and legitimately
    make the prefix longer than anything this run detected: a chapter
    whose first two batches were answered from the cache starts at batch
    three. Stops at the first incomplete batch rather than counting them
    all: a half-written batch must be redone whole, or the pages it never
    reached would stay pending forever.
    """
    for n, batch in enumerate(batches):
        if not all((preds_dir / f"{page.stem}.json").is_file() for page in batch):
            return n
    return len(batches)


def _publish_manifest(
    job_id: str,
    scratch: Path,
    storage: Storage,
    batch_size: int,
    chapter: AssembledChapter,
) -> None:
    """Rebuild the manifest from whatever has been detected and upload it.

    Blocking; call via ``asyncio.to_thread``. The page list is the
    submission's, not the scratch directory's: a page answered from the
    prediction cache never had its image pulled, so deriving the list
    from disk would drop it out of the chapter. Rebuilt from scratch each
    time rather than patched, so the filler-page heuristic and reading
    order are always derived from the full set of predictions on hand.
    """
    manifest = build_manifest(
        pred_dir=scratch / "preds",
        pages=chapter.specs,
        pages_base="pages",
        chapter=chapter.label,
        batch_size=batch_size,
    )
    path = write_manifest(manifest, scratch / "manifest.json")
    storage.put_file(keys.manifest_key(job_id), path, "application/json")


# ── internals ────────────────────────────────────────────────────────────


def _page_specs(refs: Sequence[PageRef]) -> list[PageSpec]:
    """The submitted page list, checked for names the pipeline can use.

    A page's name is its filename in scratch, the stem its prediction is
    stored under, and the key the manifest looks that prediction up by —
    so two pages that collide on it are two pages the manifest cannot
    tell apart, and one of them would stay pending for the life of the
    chapter. There is no safe repair: renaming would hand the client back
    a manifest naming a page it never sent. Rejecting is loud, immediate
    and lands as ``internal`` with the offending names in ``error.log``.

    The same check keeps a name from escaping the job's scratch
    directory, which is why it is a rejection rather than a sanitisation
    — ``uploads/../..`` is not a page anybody meant to send.
    """
    seen: dict[str, str] = {}
    for ref in refs:
        if ref.name in {"", ".", ".."} or PurePosixPath(ref.name).name != ref.name:
            raise ValueError(f"page name is not a plain filename: {ref.name!r}")
        stem = PurePosixPath(ref.name).stem
        if stem in seen:
            raise ValueError(
                f"pages {seen[stem]!r} and {ref.name!r} would share one "
                "prediction file; page names must be distinct"
            )
        seen[stem] = ref.name
    return [PageSpec(name=r.name, width=r.width, height=r.height) for r in refs]


def _chapter_label(meta: ChapterMeta) -> str:
    """What the reader shows as the chapter's name.

    Series and number, because that is what a reader recognises and what
    they submitted. ``title`` is deliberately left out: it is optional,
    often long, and the manifest's label is a heading rather than a
    citation.
    """
    return " ".join(part for part in (meta.series, meta.chapter) if part) or "chapter"


def _collect_pages(pages_dir: Path, specs: Sequence[PageSpec]) -> list[Path]:
    """The chapter's pages, in submitted order, as paths in scratch.

    Order and membership come from the submission rather than from
    ``iterdir``: the directory holds only the pages that had to be
    pulled, since one answered from the prediction cache never had its
    image fetched. Those paths do not exist on disk, and nothing
    dereferences them — the detector is only ever handed pages that
    still need predicting, and the manifest takes its dimensions from
    the page list.
    """
    return [pages_dir / spec.name for spec in specs]


async def _pull_pages(
    refs: Sequence[PageRef],
    job_id: str,
    storage: Storage,
    *,
    pages_dir: Path,
    preds_dir: Path,
    detector: str,
    revision: str,
    concurrency: int,
) -> None:
    """Put every page's answer in scratch: a prediction, or an image.

    Each pull is one round-trip, so they run several at a time — the
    difference between seconds and tens of seconds for a chapter's worth
    of pages, and the same reasoning the knob was named for when it
    bounded page *downloads*.
    """
    gate = asyncio.Semaphore(concurrency)

    async def _one(ref: PageRef) -> None:
        async with gate:
            await asyncio.to_thread(
                _pull_page,
                ref,
                job_id,
                storage,
                pages_dir=pages_dir,
                preds_dir=preds_dir,
                detector=detector,
                revision=revision,
            )

    results = await asyncio.gather(
        *(_one(ref) for ref in refs), return_exceptions=True
    )
    # Every pull is allowed to settle before a failure is surfaced:
    # run_job deletes scratch on its way out, and doing that underneath
    # a thread still writing into it turns one clear failure into two
    # confusing ones.
    for result in results:
        if isinstance(result, BaseException):
            raise result


def _pull_page(
    ref: PageRef,
    job_id: str,
    storage: Storage,
    *,
    pages_dir: Path,
    preds_dir: Path,
    detector: str,
    revision: str,
) -> None:
    """Blocking; one page's way into scratch.

    The cache is tried first because a hit answers the page outright —
    no image to pull, no detection to run. ``pages.json`` records which
    pages the client was *asked* to upload, but that answer was given at
    submit time and the cache is global: the same page can have been
    panelled by somebody else's chapter in between, and noticing is
    worth one extra round-trip on the pages where it hasn't.
    """
    try:
        cached = storage.get_bytes(keys.pred_cache_key(detector, revision, ref.hash))
    except KeyError:
        pass
    else:
        _adopt_prediction(cached, ref.name, preds_dir)
        return

    try:
        storage.download_to(keys.upload_key(job_id, ref.hash), pages_dir / ref.name)
    except KeyError as e:
        # Either the client never finished uploading, or the upload was
        # swept out from under a job that sat in the queue too long.
        # Both are repaired by submitting the chapter again, so this is
        # not a verdict on the chapter — see MissingPagesError.
        raise MissingPagesError(
            f"page {ref.name} has neither a cached prediction nor uploaded bytes"
        ) from e


def _adopt_prediction(raw: bytes, name: str, preds_dir: Path) -> None:
    """Write a cached prediction into scratch under this job's page name.

    The cache is keyed by page content, so what comes back carries
    whatever filename the chapter that first panelled the page used.
    Everything downstream keys on *this* chapter's name — the manifest
    looks its predictions up by it — so the ``image`` field is rewritten
    whenever it differs. Round-tripping through the loader rather than
    patching the JSON is also what makes a corrupt cache entry fail here,
    named and attributable, instead of surfacing as a page that stays
    pending for the life of the chapter.
    """
    dest = preds_dir / f"{PurePosixPath(name).stem}.json"
    dest.write_bytes(raw)
    ann = load_predictions(dest)
    if ann.image != name:
        write_predictions([replace(ann, image=name)], preds_dir)


def _download_prefix(
    storage: Storage, key_prefix: str, local_dir: Path, concurrency: int
) -> None:
    """Blocking fetch of every object under ``key_prefix`` into ``local_dir``.

    Only a pre-pivot chapter is stored as a prefix to be pulled wholesale
    (:func:`_restore_legacy_chapter`); everything since is fetched page
    by page, because which object answers which page is the thing the
    page list decides.
    """
    local_dir.mkdir(parents=True, exist_ok=True)
    keys_found = [k for k in storage.list_prefix(key_prefix) if not k.endswith("/")]
    if not keys_found:
        return

    with ThreadPoolExecutor(
        max_workers=min(concurrency, len(keys_found)),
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


async def _drop_uploads(storage: Storage, job_id: str) -> None:
    """Delete the client's page bytes. Best-effort, never fatal.

    They exist only to be detected, and the predictions that outlive
    them are in the cache and the job's own ``preds/``. A delete that
    fails leaves bytes for the retention sweep rather than a job that
    reports a failure it did not have.
    """
    try:
        await asyncio.to_thread(storage.delete_prefix, keys.upload_prefix(job_id))
    except Exception:  # pragma: no cover — best-effort
        logger.warning("pipeline.upload_cleanup_failed", job_id=job_id)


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

    if code not in RETRYABLE_ERROR_CODES:
        # A verdict: this chapter will not be re-run, so its uploads are
        # dead weight. A retryable failure keeps them — the submission
        # that repairs it is asked only for what is missing.
        await _drop_uploads(storage, job_id)
