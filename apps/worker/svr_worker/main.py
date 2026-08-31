"""Worker entrypoint: claim jobs from the API, run them, report back.

Runs as a DigitalOcean App Platform *Worker* component — no HTTP ingress,
which is why the worker polls the API rather than the API pushing to it.

The loop is deliberately dull. It claims up to ``worker_concurrency``
jobs at a time, runs each to completion, and keeps going regardless of
how any single job ended. The API being unreachable is treated as a
transient condition, not a reason to exit: App Platform would restart
the container into the same situation, and a worker that waits is
cheaper than one that crash-loops.
"""

from __future__ import annotations

import asyncio
import signal

import httpx
import structlog
from svr_api.logging import configure_logging
from svr_api.schemas import JobStatusUpdate, ModelInfo, QueuedJob
from svr_api.storage import Storage, build_storage

from svr.detect.base import Predictor
from svr_worker import models
from svr_worker.client import ApiClient
from svr_worker.config import WorkerSettings, get_worker_settings
from svr_worker.pipeline import run_job

logger = structlog.get_logger(__name__)


async def run_forever(
    *,
    settings: WorkerSettings,
    client: ApiClient,
    storage: Storage,
    predictor: Predictor,
    stop: asyncio.Event,
) -> None:
    """Claim-and-run until ``stop`` is set."""
    revision, device = models.describe(predictor, settings)
    model_info = ModelInfo(
        name=settings.detector,
        revision=revision,
        device=device,  # type: ignore[arg-type]
    )
    slots = asyncio.Semaphore(settings.worker_concurrency)
    running: set[asyncio.Task[None]] = set()

    async def _process(job: QueuedJob) -> None:
        # Every line emitted while this job runs — from the pipeline,
        # httpx, botocore, anything — carries the job it belongs to.
        # Isolation between concurrent jobs comes from the task context
        # copy each one gets; the clear below is belt-and-braces.
        structlog.contextvars.bind_contextvars(job_id=job.job_id)
        try:
            # Claiming is the first moment anything knows which model will
            # run this job — the API creates it with model unset.
            await client.report(job.job_id, JobStatusUpdate(model=model_info))
            await run_job(
                job_id=job.job_id,
                client=client,
                storage=storage,
                predictor=predictor,
                scratch_root=settings.scratch_dir,
                batch_size=settings.detect_batch_size,
                # The cache namespace as *configured*, which is what the
                # API probes at submit time to decide which pages it
                # needs bytes for — not `model_info.revision`, which
                # reports the checkpoint actually loaded and is
                # "unknown" for a stock magi_v2.
                detector=settings.detector,
                revision=settings.model_revision,
                download_concurrency=settings.download_concurrency,
                resume=job.resume,
            )
        except Exception:
            # run_job handles its own failures, so reaching here means
            # something outside the pipeline broke. Swallow it rather than
            # leaving an unretrieved task exception, which would surface
            # only as an asyncio warning and take the job's slot with it.
            logger.exception("worker.job.unhandled", job_id=job.job_id)
        finally:
            structlog.contextvars.clear_contextvars()
            slots.release()

    while not stop.is_set():
        await slots.acquire()
        if stop.is_set():
            slots.release()
            break
        try:
            job = await client.claim()
        except httpx.HTTPError as e:
            slots.release()
            logger.warning("worker.claim.unreachable", error=str(e))
            await asyncio.sleep(settings.reconnect_backoff_seconds)
            continue

        if job is None:
            slots.release()  # long-poll expired empty; go round again
            continue

        logger.info("worker.claimed", job_id=job.job_id, resume=job.resume)
        task = asyncio.create_task(_process(job))
        running.add(task)
        task.add_done_callback(running.discard)

    if running:
        logger.info("worker.draining", jobs=len(running))
        await asyncio.gather(*running, return_exceptions=True)


async def _amain() -> None:
    settings = get_worker_settings()
    if not settings.internal_token:
        raise RuntimeError(
            "SVR_INTERNAL_TOKEN is required and must match the API's value — "
            "it is how this worker authenticates to /internal/*."
        )

    logger.info(
        "worker.startup",
        api=settings.api_base_url,
        detector=settings.detector,
        storage=settings.storage,
        storage_prefix=settings.storage_prefix,
        concurrency=settings.worker_concurrency,
    )

    settings.scratch_dir.mkdir(parents=True, exist_ok=True)
    models.apply_thread_budget(settings)
    models.disable_unavailable_nnpack()

    storage = build_storage(settings)
    # Checkpoints are shared across environments, so they are fetched
    # from a prefix-free view of the same bucket — not from under dev/
    # or prod/. Resolved before the first claim so a missing checkpoint
    # is a boot failure, not a job failure.
    weights = await asyncio.to_thread(
        models.resolve_weights, settings, build_storage(settings, prefix="")
    )
    predictor = models.build_predictor(settings, weights)
    await models.warm(predictor, settings)

    client = ApiClient(
        base_url=settings.api_base_url,
        token=settings.internal_token,
        claim_wait_seconds=settings.claim_wait_seconds,
    )

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        # App Platform sends SIGTERM on redeploy; draining in-flight jobs
        # beats abandoning them for the API to mark interrupted.
        loop.add_signal_handler(sig, stop.set)

    try:
        await run_forever(
            settings=settings,
            client=client,
            storage=storage,
            predictor=predictor,
            stop=stop,
        )
    finally:
        await client.aclose()
        logger.info("worker.shutdown")


def main() -> None:
    settings = get_worker_settings()
    configure_logging(settings.log_level, settings.log_format)
    asyncio.run(_amain())


if __name__ == "__main__":
    main()
