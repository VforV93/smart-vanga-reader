"""Repository-root path resolution.

Provides a single anchor (``REPO_ROOT``) so callers don't sprinkle
``Path(__file__).resolve().parents[N]`` incantations across the code
base. Every caller that needs to interpret a relative path against the
repo root should route through :func:`anchor_to_repo`.

The repo root is inferred from this file's location: ``src/svr/core``
sits three levels below the repo root. If the layout ever changes, fix
it here and every consumer picks it up.
"""

from __future__ import annotations

from pathlib import Path

# src/svr/core/paths.py -> core -> svr -> src -> repo root
REPO_ROOT: Path = Path(__file__).resolve().parents[3]


def anchor_to_repo(value: Path | None) -> Path | None:
    """Return ``value`` unchanged if absolute, else prepend ``REPO_ROOT``.

    ``None`` passes through so field validators can call this on
    optional Path settings without special-casing.
    """
    if value is None or value.is_absolute():
        return value
    return REPO_ROOT / value
