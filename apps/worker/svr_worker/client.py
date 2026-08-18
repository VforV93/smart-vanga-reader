"""HTTP client for the worker↔API protocol.

Two calls, mirroring :mod:`svr_api.routes.internal`: claim a job, and
report status. Everything else the worker needs comes from storage.

Status reporting is deliberately **fire-and-forget on failure**: a
dropped progress tick is cosmetic, and a worker that abandons a job
because one PATCH timed out would be strictly worse. Terminal reports
(ready / failed) are the exception — those are retried, because losing
one strands the job until the API restarts.
"""

from __future__ import annotations

import asyncio

import httpx
import structlog
from svr_api.schemas import JobStatusUpdate, QueuedJob

logger = structlog.get_logger(__name__)

_TERMINAL_REPORT_ATTEMPTS = 5


class ApiClient:
    def __init__(
        self,
        *,
        base_url: str,
        token: str,
        claim_wait_seconds: float,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._claim_wait = claim_wait_seconds
        # Read timeout must outlast the long-poll, or every idle claim
        # would surface as a transport error instead of "no work yet".
        self._client = client or httpx.AsyncClient(
            headers={"Authorization": f"Bearer {token}"},
            timeout=httpx.Timeout(claim_wait_seconds + 10.0, connect=10.0),
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def claim(self) -> QueuedJob | None:
        """Long-poll for one job. ``None`` when the poll expired empty."""
        resp = await self._client.get(
            f"{self._base_url}/internal/jobs/next",
            params={"wait": self._claim_wait},
        )
        if resp.status_code == 204:
            return None
        resp.raise_for_status()
        return QueuedJob.model_validate(resp.json())

    async def report(
        self, job_id: str, update: JobStatusUpdate, *, terminal: bool = False
    ) -> None:
        """Push a status update. Retries only when ``terminal``."""
        attempts = _TERMINAL_REPORT_ATTEMPTS if terminal else 1
        for attempt in range(1, attempts + 1):
            try:
                resp = await self._client.post(
                    f"{self._base_url}/internal/jobs/{job_id}/status",
                    # exclude_unset preserves "not mentioned" vs "set to
                    # null" — the API applies only what we actually send.
                    json=update.model_dump(mode="json", exclude_unset=True),
                )
                resp.raise_for_status()
                return
            except Exception as e:
                if attempt == attempts:
                    logger.warning(
                        "worker.report.dropped",
                        job_id=job_id,
                        terminal=terminal,
                        error=str(e),
                    )
                    return
                await asyncio.sleep(min(2**attempt, 10))
