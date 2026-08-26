"""HTTP client for the worker↔API protocol.

Two calls, mirroring :mod:`svr_api.routes.internal`: claim a job, and
report status. Everything else the worker needs comes from storage.

Status reporting is deliberately **fire-and-forget on failure**: a
dropped progress tick is cosmetic, and a worker that abandons a job
because one PATCH timed out would be strictly worse. Terminal reports
(ready / failed) are the exception — those are retried, because losing
one strands the job until the API restarts.

The status response is also the *only* channel the API has for talking
back to a running job: workers have no ingress, so there is nowhere to
push a cancellation to. It answers with a
:class:`~svr_api.schemas.WorkerDirective`, and
:func:`raise_for_directive` turns the two non-trivial actions into
exceptions the pipeline unwinds on.
"""

from __future__ import annotations

import asyncio

import httpx
import structlog
from svr_api.schemas import JobStatusUpdate, QueuedJob, WorkerDirective

logger = structlog.get_logger(__name__)

_TERMINAL_REPORT_ATTEMPTS = 5


class JobAbandonedError(Exception):
    """The API dropped this job: nobody is waiting for it any more.

    Raised by the pipeline at a stage boundary to unwind out of the run.
    Not a failure — the API has already set the terminal state, so the
    only correct thing left to do is stop and free the slot.
    """


class JobHandedOffError(Exception):
    """The API wants this job's remaining batches back.

    Also not a failure: the chapter is openable, someone else's is not,
    and the continuation is already queued. Whatever was published for
    the last completed batch stands.
    """


def raise_for_directive(directive: WorkerDirective | None, job_id: str) -> None:
    """Act on what the API said to do next.

    ``None`` means the report never landed, and is emphatically *not* a
    verdict: a worker that quit on one timed-out POST would abandon
    chapters people are actually reading. Not knowing means carry on.
    """
    if directive is None:
        return
    if directive.action == "stop":
        raise JobAbandonedError(job_id)
    if directive.action == "hand_off":
        raise JobHandedOffError(job_id)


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
    ) -> WorkerDirective | None:
        """Push a status update. Retries only when ``terminal``.

        Returns the API's directive, or ``None`` if the report never
        landed. Callers at a stage boundary pass that to
        :func:`raise_for_directive` to find out whether to keep going.
        """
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
                try:
                    return WorkerDirective.model_validate(resp.json())
                except Exception as e:
                    # The update landed — only the answer is unreadable.
                    # Retrying would re-send a status the API already has;
                    # `None` reads as "no verdict", so the caller carries
                    # on, which is the safe way to be wrong here.
                    logger.warning(
                        "worker.report.unreadable", job_id=job_id, error=str(e)
                    )
                    return None
            except Exception as e:
                if attempt == attempts:
                    logger.warning(
                        "worker.report.dropped",
                        job_id=job_id,
                        terminal=terminal,
                        error=str(e),
                    )
                    return None
                await asyncio.sleep(min(2**attempt, 10))
        return None  # unreachable: the loop always returns
