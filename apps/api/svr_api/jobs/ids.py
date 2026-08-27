"""Deterministic jobId derivation (§4.9).

URL normalization died with the aggregator connectors (see §7, pivot of
2026-08-27). ``job_id_for`` remains the single place a ``jobId`` is
derived from a submission key; the upload flow will replace that key
with the chapter content hash.
"""

from __future__ import annotations

import hashlib


def job_id_for(key: str) -> str:
    """16 hex chars from SHA-1(key). Short enough to fit in a URL, long
    enough to avoid collision in any plausible library size.
    """
    return hashlib.sha1(key.encode()).hexdigest()[:16]
