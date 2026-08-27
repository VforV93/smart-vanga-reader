"""Shared pytest fixtures for the api test suite."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from svr_api.jobs.ids import chapter_id_for
from svr_api.schemas import QueuedJob

INTERNAL_TOKEN = "test-internal-token"


@pytest.fixture
def api_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Boot the app against an isolated local ``data_dir``.

    Nothing here loads a model: since the worker split the API process
    never imports torch, so the suite is hermetic by construction rather
    than by stubbing a predictor.

    No worker is attached, so submitted jobs sit in ``queued`` on the
    in-memory queue. Tests that need a terminal state drive the registry
    directly, or post to ``/internal/jobs/{id}/status`` the way a real
    worker would.
    """
    monkeypatch.setenv("SVR_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("SVR_STORAGE", "local")
    monkeypatch.setenv("SVR_STORAGE_PREFIX", "")
    monkeypatch.setenv("SVR_INTERNAL_TOKEN", INTERNAL_TOKEN)

    from svr_api.config import get_settings

    get_settings.cache_clear()

    from svr_api.main import create_app

    app = create_app()

    with TestClient(app) as client:
        yield client


@pytest.fixture
def worker_auth() -> dict[str, str]:
    """Headers a worker would send to the internal endpoints."""
    return {"Authorization": f"Bearer {INTERNAL_TOKEN}"}


def enqueue(client: TestClient, n: int | str = 1) -> str:
    """Create job ``n`` in the registry and queue it on the fresh lane.

    Replicates what ``POST /chapters`` did before ingestion was
    disabled, which is what most of this suite actually needs: a job
    the internal endpoints, SSE, and the reaper can act on. The
    ``test://`` source_url is opaque — nothing downstream parses it.
    """
    source = f"test://chapter/{n}"
    # A one-page chapter whose page hash encodes ``n``: content-hash
    # identity, the way the upload flow derives real ids.
    job_id = chapter_id_for([hashlib.sha256(source.encode()).hexdigest()])
    app = client.app

    async def _create_and_queue() -> None:
        await app.state.registry.create(
            job_id=job_id,
            source_url=source,
            pipeline_version="test",
        )
        await app.state.queue.put(QueuedJob(job_id=job_id, source_url=source))

    client.portal.call(_create_and_queue)
    return job_id
