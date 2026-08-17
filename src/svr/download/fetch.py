"""Concurrent page fetching, shared by every chapter source.

Both connectors face the same problem once they have an ordered list of
page URLs: fetch them fast without hammering the CDN, write them as
zero-padded files, and report progress as they land. That machinery is
here so a new source only has to answer "what are the URLs".

Two knobs that are deliberately independent:

* ``concurrency`` bounds how many fetches are **in flight**. Page
  fetches are almost entirely network wait, so overlapping them collapses
  a sum of round-trips into roughly the slowest one.
* ``delay`` bounds how fast new requests may **leave**, across all
  workers. Without it, raising concurrency would raise the burst rate as
  a side effect; with it, the source sees a higher steady rate rather
  than an unbounded spike.
"""

from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from curl_cffi import requests as cffi_requests

from svr.download.base import DownloadFailedError, PageRef

CONTENT_TYPE_EXT = {
    "image/webp": ".webp",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
}

_IMAGE_EXTS = frozenset({".jpg", ".jpeg", ".webp", ".png", ".gif"})


class RequestGate:
    """Lets at most one request start every ``delay`` seconds."""

    def __init__(self, delay: float) -> None:
        self._delay = max(0.0, delay)
        self._lock = threading.Lock()
        self._next_at = 0.0

    def wait_turn(self) -> None:
        if not self._delay:
            return
        # Sleeping under the lock is the point: it serialises the
        # departures themselves, so N workers cannot each decide they
        # are the one allowed to go now.
        with self._lock:
            now = time.monotonic()
            wait = self._next_at - now
            if wait > 0:
                time.sleep(wait)
                now = self._next_at
            self._next_at = now + self._delay


def new_session(
    headers: dict[str, str], impersonate: str | None = None
) -> cffi_requests.Session:
    """Build one HTTP session. The seam tests replace to stay offline."""
    sess = cffi_requests.Session(**({"impersonate": impersonate} if impersonate else {}))
    sess.headers.update(headers)
    return sess


class SessionPool:
    """One HTTP session per worker thread, scoped to a single chapter.

    A ``curl_cffi`` session wraps one libcurl handle, which is not safe
    to drive from several threads at once. Per-thread sessions also keep
    a warm connection to the CDN each, instead of contending for one.

    Scoped per call, not per process: headers may be pinned to the
    chapter being fetched (MangaKatana needs a ``Referer``), so a cache
    that outlived the call would hand the next chapter a session
    pointing at the previous one. :meth:`close_all` returns the handles
    rather than leaving them for the GC, which matters in a worker that
    runs for weeks.
    """

    def __init__(
        self, headers: dict[str, str], *, impersonate: str | None = None
    ) -> None:
        self._headers = headers
        self._impersonate = impersonate
        self._local = threading.local()
        self._all: list[cffi_requests.Session] = []
        self._lock = threading.Lock()

    def get(self) -> cffi_requests.Session:
        sess = getattr(self._local, "session", None)
        if sess is None:
            sess = new_session(self._headers, self._impersonate)
            self._local.session = sess
            with self._lock:
                self._all.append(sess)
        return sess

    def close_all(self) -> None:
        with self._lock:
            sessions, self._all = self._all, []
        for sess in sessions:
            # Best-effort teardown: a handle that refuses to close is not
            # a reason to fail a chapter that already downloaded.
            with contextlib.suppress(Exception):
                sess.close()


def download_image(
    sess: cffi_requests.Session, url: str, out_dir: Path, stem: str
) -> Path:
    """Fetch one image and write it as ``{stem}{ext}``, atomically."""
    r = sess.get(url, timeout=60)
    r.raise_for_status()
    ctype = (r.headers.get("content-type") or "").split(";")[0].strip().lower()
    # Fall back to the URL extension if the server didn't send a useful
    # content-type — some CDN paths return application/octet-stream.
    ext = CONTENT_TYPE_EXT.get(ctype)
    if ext is None:
        url_ext = "." + url.rsplit(".", 1)[-1].lower().split("?")[0]
        ext = url_ext if url_ext in _IMAGE_EXTS else ".img"
    dest = out_dir / f"{stem}{ext}"
    tmp = dest.with_suffix(dest.suffix + ".part")
    tmp.write_bytes(r.content)
    tmp.rename(dest)
    return dest


def fetch_pages(
    refs: list[PageRef],
    out_dir: Path,
    *,
    sessions: SessionPool,
    delay: float = 0.3,
    overwrite: bool = False,
    concurrency: int = 6,
    on_progress: Callable[[int, int], None] | None = None,
    downloader: Callable[[cffi_requests.Session, str, Path, str], Path] | None = None,
) -> list[dict]:
    """Fetch every page in ``refs`` into ``out_dir``.

    Returns one manifest entry per page, in page order. ``on_progress``
    is called as ``(done, total)`` after each page completes; ``done`` is
    a completed count and rises monotonically — it is not a page index,
    because concurrent fetches finish out of order.

    ``downloader`` is injectable so tests can avoid the network, and is
    resolved at call time rather than bound as a default so that patching
    :func:`download_image` on this module also takes effect.
    """
    fetch_one = downloader or download_image
    total = len(refs)
    width = max(3, len(str(total)))

    entries: dict[int, dict] = {}
    done = 0
    report_lock = threading.Lock()

    def _completed(index: int, entry: dict) -> None:
        nonlocal done
        with report_lock:
            entries[index] = entry
            done += 1
            current = done
        if on_progress is not None:
            on_progress(current, total)

    gate = RequestGate(delay)

    def _fetch(ref: PageRef) -> None:
        stem = f"{ref.index:0{width}d}"
        existing = next(
            (p for p in out_dir.glob(f"{stem}.*") if p.suffix != ".part"), None
        )
        if existing is not None and not overwrite:
            _completed(
                ref.index,
                {
                    "index": ref.index,
                    "file": existing.name,
                    "url": ref.url,
                    "skipped": True,
                },
            )
            return
        gate.wait_turn()
        try:
            dest = fetch_one(sessions.get(), ref.url, out_dir, stem)
        except Exception as e:
            raise DownloadFailedError(
                f"failed to download page {ref.index}/{total} from {ref.url}: {e}"
            ) from e
        _completed(ref.index, {"index": ref.index, "file": dest.name, "url": ref.url})

    workers = max(1, min(concurrency, total)) if total else 1
    if workers == 1:
        for ref in refs:
            _fetch(ref)
    else:
        with ThreadPoolExecutor(
            max_workers=workers, thread_name_prefix="svr-download"
        ) as pool:
            futures = [pool.submit(_fetch, ref) for ref in refs]
            try:
                for fut in futures:
                    fut.result()
            finally:
                # The first failure is the one we report; stop paying for
                # pages nobody will read. Already-running fetches finish.
                for fut in futures:
                    fut.cancel()

    return [entries[i] for i in sorted(entries)]
