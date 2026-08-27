"""Deterministic jobId derivation (§4.9).

A chapter is identified by its content: the job id is derived from the
ordered list of its page hashes, so two people submitting byte-identical
chapters collapse to one job, one manifest, and one set of predictions —
without either ever seeing the other's upload. URL-based identity died
with the aggregator connectors (see §7, pivot of 2026-08-27).

The id is 32 hex chars (128 bits of SHA-256). Shorter would be tempting
for URLs, but the id keys a cache shared between users: at 64 bits a
collision is ~2^32 work, well inside one GPU-day, and whoever finds one
overwrites someone else's chapter. 128 bits puts that out of reach.
"""

from __future__ import annotations

import hashlib


def chapter_id_for(page_hashes: list[str]) -> str:
    """Derive the job id from the ordered page content hashes.

    Order matters: the same pages in a different order are a different
    chapter (the manifest's page order is part of what the id names).
    Page hashes are the client-computed SHA-256 of each page's raw image
    bytes, lowercase hex; the server re-verifies them at upload.
    """
    joined = "\n".join(h.strip().lower() for h in page_hashes)
    return hashlib.sha256(joined.encode()).hexdigest()[:32]
