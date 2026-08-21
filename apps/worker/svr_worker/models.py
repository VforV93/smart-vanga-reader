"""Detector construction and CPU thread budgeting.

Moved from the API's lifespan in the worker split — this is now the only
process that imports torch. Heavy imports stay inside the branches so
selecting one detector never pays the import cost of the others.
"""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

import structlog
from svr_api.storage import Storage

from svr.detect.base import Predictor
from svr_worker.config import WorkerSettings
from svr_worker.weights import ensure_local_weights

logger = structlog.get_logger(__name__)


def apply_thread_budget(settings: WorkerSettings) -> None:
    """Pin torch/OpenMP thread counts before any model is loaded.

    Must run before the first torch import that spins up a thread pool —
    ``torch.set_num_threads`` after the fact is unreliable, and OpenMP
    reads its env var once. Without this, N concurrent jobs each default
    to one thread per core and the resulting oversubscription is slower
    than running them serially (§10 of the deployment note).
    """
    threads = str(settings.model_threads)
    os.environ.setdefault("OMP_NUM_THREADS", threads)
    os.environ.setdefault("MKL_NUM_THREADS", threads)

    import torch  # heavy import; deliberately inside the function

    torch.set_num_threads(settings.model_threads)
    logger.info(
        "worker.threads",
        concurrency=settings.worker_concurrency,
        model_threads=settings.model_threads,
    )


def disable_unavailable_nnpack() -> None:
    """Stop torch re-probing a convolution backend this CPU lacks.

    NNPACK is one of the CPU convolution backends torch will try. App
    Platform's shared vCPUs do not expose what it needs, so on the
    deployed hardware every convolution probes it, fails, and writes

        [W...] Could not initialize NNPACK! Reason: Unsupported hardware.

    Measured in production at roughly five lines a second for the length
    of a chapter — thousands per job, burying the pipeline's own output.
    None of it is reachable from :mod:`svr_api.logging`: it is written to
    stderr from C++, so it carries no ``message_json`` and no log level
    suppresses it.

    Switching the backend off costs nothing where the warning appears,
    because there it was never usable in the first place.
    :func:`is_available` reports what the *hardware* supports rather than
    whether the backend is enabled, so this only ever disables something
    already reported unusable — a machine whose CPU does support NNPACK
    keeps it, and local runs are unaffected.
    """
    import torch  # heavy import; deliberately inside the function

    if torch.backends.nnpack.is_available():
        return
    torch.backends.nnpack.set_flags(False)
    # One line a boot, and the only evidence the switch engaged: the
    # thing it suppresses is the absence of thousands of others.
    logger.info("worker.nnpack_disabled")


def resolve_weights(settings: WorkerSettings, storage: Storage) -> Path | None:
    """Local directory the detector should load fine-tuned weights from.

    ``None`` for detectors that pull from the HuggingFace hub and need no
    checkpoint of ours. With ``model_source=spaces`` this downloads on
    first call; ``storage`` must be a **prefix-free** backend, since
    checkpoints are shared across environments rather than isolated by
    them.
    """
    if settings.detector != "magi_v2_ultra":
        # magi_v2 loads from the hub; magi_v3 is offline-only (CLAUDE.md
        # invariant 4) and keeps reading its configured local adapter.
        return settings.magi_v3_adapter if settings.detector == "magi_v3" else None

    if settings.model_source == "local":
        if settings.magi_v2_ultra_weights is None:
            raise RuntimeError(
                "SVR_DETECTOR=magi_v2_ultra with SVR_MODEL_SOURCE=local requires "
                "SVR_MAGI_V2_ULTRA_WEIGHTS to point at the HF save directory."
            )
        return settings.magi_v2_ultra_weights

    return ensure_local_weights(
        storage=storage,
        name=settings.detector,
        revision=settings.model_revision,
        cache_root=settings.model_cache_dir,
    )


def build_predictor(settings: WorkerSettings, weights: Path | None = None) -> Predictor:
    """Instantiate the configured detector (weights not yet loaded).

    ``weights`` comes from :func:`resolve_weights` — passed in rather
    than re-derived so the download happens exactly once, at a point
    where failures are still a boot error.
    """
    if settings.detector in ("magi_v3", "magi_v3_vanilla"):
        from svr.detect.magi_v3 import MagiV3Predictor  # heavy import; keep lazy

        adapter = weights if settings.detector == "magi_v3" else None
        return MagiV3Predictor(
            adapter_dir=adapter,
            device=settings.device,
            dtype=settings.magi_v3_dtype,
            num_beams=settings.magi_v3_num_beams,
        )

    if settings.detector == "magi_v2_ultra":
        from svr.detect.magi_v2_ultra import MagiV2UltraPredictor  # heavy; keep lazy

        if weights is None:
            raise RuntimeError(
                "SVR_DETECTOR=magi_v2_ultra needs a weights directory — see "
                "resolve_weights()."
            )
        return MagiV2UltraPredictor(
            weights_dir=weights,
            device=settings.device,
            score_threshold=settings.magi_v2_ultra_score_threshold,
        )

    from svr.detect.magi_v2 import MagiV2Predictor  # heavy import; keep lazy

    return MagiV2Predictor(
        device=settings.device,
        upsample=settings.upsample,
        text_nms_iou=settings.magi_v2_text_nms_iou,
        text_containment_suppression=settings.magi_v2_text_containment,
    )


async def warm(predictor: Predictor, settings: WorkerSettings) -> None:
    """Load weights up front so no user waits out the cold start.

    Off-loaded to a thread because it reads ~1 GB and would otherwise
    block the claim loop.
    """
    if not settings.warm_model:
        logger.info("worker.warmup.skipped", detector=settings.detector)
        return
    logger.info("worker.warmup.start", detector=settings.detector)
    await asyncio.to_thread(predictor._ensure_loaded)
    logger.info(
        "worker.warmup.done",
        detector=settings.detector,
        device=str(predictor._device),
    )


def describe(predictor: Predictor, settings: WorkerSettings) -> tuple[str, str]:
    """``(revision, device)`` for the ModelInfo the worker reports.

    ``_device`` is ``None`` until weights load, and magi_v2 stores a str
    where magi_v3 stores a ``torch.device`` — normalise both.
    """
    raw = predictor._device
    if raw is None:
        device = settings.device if settings.device in {"cuda", "mps", "cpu"} else "cpu"
    else:
        device = getattr(raw, "type", raw)
    return _revision(predictor, settings), str(device)


def _revision(predictor: Predictor, settings: WorkerSettings) -> str:
    """Best available identifier for the weights in use.

    ModelInfo exists so a cached chapter stays traceable to what built
    it, and no detector in the v2 family carries a ``revision``
    attribute — so the plain ``getattr`` fallback reported "unknown" for
    every locally-checkpointed run, which is precisely the case that
    needs tracing. Fall back to the checkpoint directory name, which is
    what actually distinguishes one fine-tune from the next
    (``step-12000`` vs ``final``).
    """
    declared = getattr(predictor, "revision", None)
    if declared:
        return str(declared)
    if settings.detector == "magi_v2_ultra":
        # Fetched checkpoints are identified by the revision they were
        # published under; local ones by their directory name.
        if settings.model_source == "spaces":
            return settings.model_revision
        if settings.magi_v2_ultra_weights:
            return settings.magi_v2_ultra_weights.name
    if settings.detector == "magi_v3" and settings.magi_v3_adapter:
        return settings.magi_v3_adapter.name
    return "unknown"
