"""Storage keys for a job's artifacts.

One place that knows how a job's artifacts are laid out, so the registry,
the pipeline runner, and the read endpoints cannot drift from each other.
Keys are relative to the storage backend's prefix — see
:mod:`svr_api.storage`.

Layout::

    jobs/{job_id}/status.json
    jobs/{job_id}/error.log
    jobs/{job_id}/manifest.json
    jobs/{job_id}/pages/{filename}
    jobs/{job_id}/preds/{filename}
"""

from __future__ import annotations

JOBS_ROOT = "jobs/"


def job_prefix(job_id: str) -> str:
    return f"{JOBS_ROOT}{job_id}/"


def status_key(job_id: str) -> str:
    return f"{job_prefix(job_id)}status.json"


def error_log_key(job_id: str) -> str:
    return f"{job_prefix(job_id)}error.log"


def manifest_key(job_id: str) -> str:
    return f"{job_prefix(job_id)}manifest.json"


def pages_prefix(job_id: str) -> str:
    return f"{job_prefix(job_id)}pages/"


def page_key(job_id: str, filename: str) -> str:
    return f"{pages_prefix(job_id)}{filename}"


def preds_prefix(job_id: str) -> str:
    return f"{job_prefix(job_id)}preds/"


def pred_key(job_id: str, filename: str) -> str:
    return f"{preds_prefix(job_id)}{filename}"


def job_id_from_status_key(key: str) -> str | None:
    """Inverse of :func:`status_key`, for startup recovery scans.

    Returns ``None`` for anything that isn't a job status key so a stray
    object under ``jobs/`` can't be mistaken for a job.
    """
    if not key.startswith(JOBS_ROOT) or not key.endswith("/status.json"):
        return None
    middle = key[len(JOBS_ROOT) : -len("/status.json")]
    return middle if middle and "/" not in middle else None
