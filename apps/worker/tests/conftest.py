"""Shared helpers for the worker suite.

Detection takes the chapter as assembly resolved it — the ordered page
list, the label, and the content hashes the prediction cache is keyed by
— rather than reading whatever happens to be in scratch. Tests that
drive `_do_detect` directly need one of those, and it is the same shape
in every one of them.
"""

from __future__ import annotations

from pathlib import PurePosixPath

import pytest
from svr_worker.pipeline import AssembledChapter

from svr.reader.manifest import PageSpec


@pytest.fixture
def chapter_of():
    """Factory: an :class:`AssembledChapter` over the given page names."""

    def _make(
        names: list[str], *, width: int = 500, height: int = 800
    ) -> AssembledChapter:
        return AssembledChapter(
            label="chapter",
            specs=[PageSpec(name=n, width=width, height=height) for n in names],
            hash_by_stem={PurePosixPath(n).stem: f"hash-of-{n}" for n in names},
        )

    return _make
