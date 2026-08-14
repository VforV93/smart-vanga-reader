"""Repository-root path resolution.

Provides a single anchor (``REPO_ROOT``) so callers don't sprinkle
``Path(__file__).resolve().parents[N]`` incantations across the code
base. Every caller that needs to interpret a relative path against the
repo root should route through :func:`anchor_to_repo`.

The root is inferred from this file's location: ``src/svr/core`` sits
three levels below the repo root. That inference only holds for a source
checkout or an editable install — in a container the package lives in
``site-packages`` and the same arithmetic lands on the Python prefix,
turning a relative ``data`` into ``/usr/local/lib/python3.12/data``.
``SVR_REPO_ROOT`` overrides it for exactly that case; the images set it.
"""

from __future__ import annotations

import os
from pathlib import Path


def _resolve_root() -> Path:
    override = os.environ.get("SVR_REPO_ROOT")
    if override:
        return Path(override).resolve()
    # src/svr/core/paths.py -> core -> svr -> src -> repo root
    return Path(__file__).resolve().parents[3]


REPO_ROOT: Path = _resolve_root()


def anchor_to_repo(value: Path | None) -> Path | None:
    """Return ``value`` unchanged if absolute, else prepend ``REPO_ROOT``.

    ``None`` passes through so field validators can call this on
    optional Path settings without special-casing.
    """
    if value is None or value.is_absolute():
        return value
    return REPO_ROOT / value
