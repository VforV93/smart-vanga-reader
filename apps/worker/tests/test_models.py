"""Tests for the worker's torch runtime configuration.

The NNPACK switch only does anything on hardware that cannot run the
backend, which is the deployed CPU and not the machine running these
tests. Both branches are therefore driven by faking what torch reports
about the hardware, which is the only input the decision has.
"""

from __future__ import annotations

import pytest
import torch
from svr_worker import models


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    """Record what the backend is switched to, without switching it."""
    recorded: list[bool] = []
    monkeypatch.setattr(
        torch.backends.nnpack,
        "set_flags",
        lambda enabled: recorded.append(enabled),
    )
    return recorded


def test_leaves_nnpack_alone_when_the_cpu_supports_it(
    monkeypatch: pytest.MonkeyPatch, calls: list[bool]
) -> None:
    """A working backend is never disabled — including on a dev box."""
    monkeypatch.setattr(torch.backends.nnpack, "is_available", lambda: True)

    models.disable_unavailable_nnpack()

    assert calls == []


def test_disables_nnpack_when_the_cpu_cannot_run_it(
    monkeypatch: pytest.MonkeyPatch, calls: list[bool]
) -> None:
    """The deployed case: unusable backend switched off, once."""
    monkeypatch.setattr(torch.backends.nnpack, "is_available", lambda: False)

    models.disable_unavailable_nnpack()

    assert calls == [False]
