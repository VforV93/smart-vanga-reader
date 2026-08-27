"""Storage keys for a job's artifacts.

One place that knows how a job's artifacts are laid out, so the registry,
the pipeline runner, and the read endpoints cannot drift from each other.
Keys are relative to the storage backend's prefix — see
:mod:`svr_api.storage`.

Layout::

    jobs/{job_id}/status.json
    jobs/{job_id}/error.log
    jobs/{job_id}/manifest.json
    jobs/{job_id}/pages.json            # ordered page list (§4.9)
    jobs/{job_id}/pages/{filename}
    jobs/{job_id}/preds/{filename}
    uploads/{job_id}/{page_hash}        # transient page bytes
    preds/{detector}/{revision}/{page_hash}.json   # global cache

Two prefixes sit outside ``jobs/`` deliberately. ``uploads/`` holds the
only copies of user page bytes; the worker deletes it on ``ready`` and
on non-retryable failures, and keeps it across hand-offs and retryable
failures so a continuation or resubmission still finds its pages
(§4.8). Nothing under ``jobs/`` can be assumed to contain source
images. ``preds/`` is the cross-user prediction cache: keyed by
page content hash and namespaced by detector+revision, because the same
page panelled by two model versions is two different (and differently
shaped) answers. Predictions are geometry about a page, not a copy of
it, which is why this cache may be shared between users when the page
bytes themselves never are.
"""

from __future__ import annotations

JOBS_ROOT = "jobs/"
UPLOADS_ROOT = "uploads/"
PRED_CACHE_ROOT = "preds/"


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


def pages_manifest_key(job_id: str) -> str:
    """The submission's ordered page list: name, hash, dimensions."""
    return f"{job_prefix(job_id)}pages.json"


def upload_prefix(job_id: str) -> str:
    return f"{UPLOADS_ROOT}{job_id}/"


def upload_key(job_id: str, page_hash: str) -> str:
    return f"{upload_prefix(job_id)}{page_hash}"


def pred_cache_key(detector: str, revision: str, page_hash: str) -> str:
    return f"{PRED_CACHE_ROOT}{detector}/{revision}/{page_hash}.json"


def job_id_from_status_key(key: str) -> str | None:
    """Inverse of :func:`status_key`, for startup recovery scans.

    Returns ``None`` for anything that isn't a job status key so a stray
    object under ``jobs/`` can't be mistaken for a job.
    """
    if not key.startswith(JOBS_ROOT) or not key.endswith("/status.json"):
        return None
    middle = key[len(JOBS_ROOT) : -len("/status.json")]
    return middle if middle and "/" not in middle else None
