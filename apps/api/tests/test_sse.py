"""SSE integration tests for GET /jobs/{id}/events."""

from __future__ import annotations

import asyncio
import json
import threading

from fastapi.testclient import TestClient
from svr_api.jobs.registry import JobRegistry
from svr_api.schemas import JobState

_URL = "https://mangakatana.com/manga/boku-no-hero-academia.551/c1"


def _parse_sse_events(body: str) -> list[dict]:
    """Very small SSE parser — enough for our fixed 'event: status' format."""
    events: list[dict] = []
    for block in body.strip().split("\n\n"):
        if not block.strip():
            continue
        event: dict[str, str] = {}
        for line in block.split("\n"):
            if ":" not in line:
                continue
            k, _, v = line.partition(":")
            event[k.strip()] = v.strip()
        events.append(event)
    return events


def test_unknown_job_404(api_client: TestClient):
    r = api_client.get("/jobs/nope/events")
    assert r.status_code == 404


def test_stream_emits_initial_then_terminal(api_client: TestClient):
    posted = api_client.post("/chapters", json={"url": _URL}).json()
    job_id = posted["job_id"]

    # Drive the job to terminal from a background thread so the SSE
    # response has something to stream and then close on.
    registry: JobRegistry = api_client.app.state.registry

    def drive() -> None:
        # TestClient runs each request in its own event loop, so we
        # cannot reach into it. Use asyncio.run for our updates.
        async def _go() -> None:
            await asyncio.sleep(0.05)
            await registry.update(job_id, state=JobState.downloading,
                                  message="Downloading page 1 of 1…")
            await asyncio.sleep(0.02)
            await registry.update(job_id, state=JobState.ready, message="Ready!")
        asyncio.run(_go())

    # Kick the driver, then open the SSE stream. Because TestClient blocks
    # on the response until it's closed, the driver must run in another
    # thread and use its own loop — the registry's in-memory state is
    # shared across loops (plain dicts), so this works despite the
    # asyncio.Lock objects being loop-affiliated (subscribe uses those
    # locks only briefly and updates go through the same test-thread loop).
    t = threading.Thread(target=drive)
    t.start()
    try:
        r = api_client.get(f"/jobs/{job_id}/events", timeout=5)
    finally:
        t.join()
    assert r.status_code == 200
    events = _parse_sse_events(r.text)
    states = [json.loads(e["data"])["state"] for e in events if "data" in e]
    # We expect at minimum the terminal state; ordering guarantees the
    # first emission is the current snapshot at connect time.
    assert states[-1] == "ready"
    assert events[0].get("event") == "status"
