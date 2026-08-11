"""POST /chapters — submit a MangaKatana chapter URL for processing.

Cache semantics live here (§4.9): existing jobs — including failed ones
— are returned as-is with 200. Fresh submissions return 202.
"""

from __future__ import annotations

import asyncio
import importlib.metadata
import logging

import json
from pathlib import PurePosixPath

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse

from svr.download.mangakatana import InvalidUrlError

from svr_api.jobs.ids import job_id_for, normalize_url
from svr_api.jobs.registry import JobRegistry
from svr_api.jobs.runner import run_pipeline
from svr_api.schemas import CreateChapterRequest, JobStatus, Manifest, ModelInfo

logger = logging.getLogger(__name__)

router = APIRouter(tags=["chapters"])


@router.post("/chapters", response_model=JobStatus)
async def create_chapter(
    payload: CreateChapterRequest,
    request: Request,
    response: Response,
) -> JobStatus:
    registry: JobRegistry = request.app.state.registry
    settings = request.app.state.settings
    predictor = request.app.state.predictor
    run_impl = getattr(request.app.state, "run_pipeline", run_pipeline)  # test hook

    try:
        normalized = normalize_url(str(payload.url), settings.allowed_hosts)
    except InvalidUrlError as e:
        raise HTTPException(
            status_code=400,
            detail={"code": "invalid_url", "message": str(e)},
        )

    job_id = job_id_for(normalized)

    async with registry.create_lock:
        existing = registry.get(job_id)
        if existing is not None:
            response.status_code = 200  # cache hit / join in-flight
            return existing

        # ModelInfo.device is a concrete choice; the predictor resolves
        # "auto" only after weights are loaded. When the model hasn't been
        # warmed (dev with SVR_WARM_MODEL=false), fall back to "cpu" as a
        # placeholder — the field is metadata, not a runtime knob.
        raw_device = predictor._device
        if raw_device is None:
            resolved_device = (
                settings.device if settings.device in {"cuda", "mps", "cpu"} else "cpu"
            )
        else:
            # magi_v2 stores a str; magi_v3 stores a torch.device.
            resolved_device = getattr(raw_device, "type", raw_device)
        model_info = ModelInfo(
            name=settings.detector,
            revision=getattr(predictor, "revision", "unknown") or "unknown",
            device=resolved_device,
        )
        try:
            pipeline_version = importlib.metadata.version("smart-vanga-reader")
        except importlib.metadata.PackageNotFoundError:
            pipeline_version = "unknown"

        status = await registry.create(
            job_id=job_id,
            source_url=normalized,
            model=model_info,
            pipeline_version=pipeline_version,
        )

    asyncio.create_task(
        run_impl(
            job_id=job_id,
            source_url=normalized,
            registry=registry,
            predictor=predictor,
        )
    )
    response.status_code = 202
    return status


# ── Manifest + page image serving (§4.7 / §4.8) ──────────────────────────


_ALLOWED_IMAGE_SUFFIXES = frozenset({".webp", ".jpg", ".jpeg", ".png"})


@router.get(
    "/chapters/{job_id}/manifest",
    response_model=Manifest,
    responses={409: {"description": "Job exists but is not ready yet."}},
)
async def get_manifest(job_id: str, request: Request):
    registry: JobRegistry = request.app.state.registry
    status = registry.get(job_id)
    if status is None:
        raise HTTPException(status_code=404, detail="job not found")
    if status.state.value != "ready":
        # Return the current status so the client can react (e.g. re-open SSE).
        return JSONResponse(
            status_code=409,
            content={
                "detail": "job not ready",
                "status": json.loads(status.model_dump_json()),
            },
        )

    manifest_path = registry.job_dir(job_id) / "manifest.json"
    if not manifest_path.exists():
        raise HTTPException(status_code=500, detail="manifest missing on disk")

    raw = json.loads(manifest_path.read_text())
    # Rewrite pages_base so the reader iframe can fetch images regardless
    # of where the reader HTML itself is hosted (§4.8). The on-disk value
    # stays relative so the standalone `svr-reader serve` CLI keeps
    # working.
    raw["pages_base"] = f"/chapters/{job_id}/pages"
    return JSONResponse(content=raw)


@router.get("/chapters/{job_id}/pages/{filename}")
async def get_page_image(job_id: str, filename: str, request: Request):
    registry: JobRegistry = request.app.state.registry
    if registry.get(job_id) is None:
        raise HTTPException(status_code=404, detail="job not found")

    # Reject anything that looks like path traversal — a filename must be
    # a plain basename with an allowed image extension.
    safe = PurePosixPath(filename)
    if safe.name != filename or safe.suffix.lower() not in _ALLOWED_IMAGE_SUFFIXES:
        raise HTTPException(status_code=400, detail="invalid filename")

    path = registry.job_dir(job_id) / "pages" / filename
    if not path.is_file():
        raise HTTPException(status_code=404, detail="page not found")

    # Pages are immutable once written — safe to cache aggressively.
    return FileResponse(
        path,
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )
