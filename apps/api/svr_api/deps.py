"""FastAPI dependency helpers.

Currently thin — grows as we add the registry, runner, and predictor
dependencies over the next tasks.
"""

from __future__ import annotations

from fastapi import Request

from svr_api.config import Settings


def get_settings_dep(request: Request) -> Settings:
    """Return the ``Settings`` instance stashed on the app state by the
    lifespan. Prefer this to importing ``get_settings`` directly so tests
    can override via ``app.dependency_overrides``.
    """
    return request.app.state.settings
