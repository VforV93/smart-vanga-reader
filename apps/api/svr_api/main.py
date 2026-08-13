"""FastAPI application entry-point.

Boots the app with:
    * settings loaded from env / .env
    * the configured detector (SVR_DETECTOR — magi_v2, magi_v2_ultra,
      magi_v3, or magi_v3_vanilla) warmed up in the lifespan (per §4.6
      of the design doc) so the first user request pays no cold-start cost
    * CORS middleware (dev only; prod is same-origin)
    * a ``/healthz`` endpoint

Routes are added in subsequent tasks. This file stays lean — its job
is orchestration, not endpoint logic.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from svr.detect.base import Predictor
from svr_api.config import Settings, get_settings
from svr_api.jobs.registry import JobRegistry
from svr_api.routes import chapters as chapters_routes
from svr_api.routes import jobs as jobs_routes
from svr_api.storage import build_storage

logger = structlog.get_logger(__name__)


def _configure_logging() -> None:
    """Route stdlib + structlog through a JSON renderer so log output is
    grep-friendly. Called once at import."""
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(logging.INFO),
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )


_configure_logging()


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    settings = get_settings()
    logger.info(
        "api.startup",
        storage=settings.storage,
        storage_prefix=settings.storage_prefix,
        data_dir=str(settings.data_dir),
        device=settings.device,
    )

    # Scratch is local regardless of backend — the pipeline hands real
    # paths to svr.download and the detectors.
    settings.scratch_dir.mkdir(parents=True, exist_ok=True)

    storage = build_storage(settings)
    app.state.storage = storage

    registry = JobRegistry(storage, tick_hz=settings.sse_tick_hz)
    registry.load_from_storage()  # non-terminal jobs → failed(interrupted), §4.11
    app.state.registry = registry

    predictor = await _build_predictor(settings)
    app.state.predictor = predictor
    app.state.settings = settings

    yield

    logger.info("api.shutdown")


async def _build_predictor(settings: Settings) -> Predictor:
    """Instantiate the configured predictor and (optionally) preload weights.

    Preloading is off-loaded to a worker thread because it reads a ~1 GB
    model and would otherwise block the event loop.
    """
    predictor: Predictor
    if settings.detector in ("magi_v3", "magi_v3_vanilla"):
        from svr.detect.magi_v3 import MagiV3Predictor  # heavy import; keep lazy

        adapter = (
            settings.magi_v3_adapter if settings.detector == "magi_v3" else None
        )
        predictor = MagiV3Predictor(
            adapter_dir=adapter,
            device=settings.device,
            dtype=settings.magi_v3_dtype,
            num_beams=settings.magi_v3_num_beams,
        )
    elif settings.detector == "magi_v2_ultra":
        from svr.detect.magi_v2_ultra import MagiV2UltraPredictor  # heavy import; keep lazy

        if settings.magi_v2_ultra_weights is None:
            raise RuntimeError(
                "SVR_DETECTOR=magi_v2_ultra requires SVR_MAGI_V2_ULTRA_WEIGHTS to point "
                "at the fine-tuned HF save directory."
            )
        predictor = MagiV2UltraPredictor(
            weights_dir=settings.magi_v2_ultra_weights,
            device=settings.device,
            score_threshold=settings.magi_v2_ultra_score_threshold,
        )
    else:
        from svr.detect.magi_v2 import MagiV2Predictor  # heavy import; keep lazy

        predictor = MagiV2Predictor(device=settings.device, upsample=settings.upsample)

    if settings.warm_model:
        logger.info(
            "model.warmup.start", detector=settings.detector, device=settings.device
        )
        await asyncio.to_thread(predictor._ensure_loaded)
        logger.info(
            "model.warmup.done", detector=settings.detector, device=predictor._device
        )
    else:
        logger.info("model.warmup.skipped", detector=settings.detector)
    return predictor


def create_app() -> FastAPI:
    app = FastAPI(
        title="Smart Vanga Reader API",
        version="0.0.1",
        lifespan=lifespan,
    )

    settings = get_settings()
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/healthz", tags=["meta"])
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    app.include_router(chapters_routes.router)
    app.include_router(jobs_routes.router)

    return app


app = create_app()
