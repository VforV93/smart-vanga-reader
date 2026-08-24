"""Pre-build a chapter catalog in storage for chosen series.

Pulls whole series once, via the entitled MangaPlus client, and stores
each chapter as a zip of its page images plus title/chapter metadata (see
:mod:`svr_api.catalog`). Once built, opening any of those chapters skips
the source entirely — the worker unzips it from storage and only pays
detection, which it caches anyway.

    .venv/bin/python scripts/build_catalog.py --title 100017 --title 100034

To pick up chapters MangaPlus published after a title was archived, refresh
from the catalog index — no title ids required. Completed and one-shot
series are skipped (they do not grow); pass ``--all-statuses`` to include
them. ``--check`` rewrites catalog metadata and lists the gaps, but does
not download:

    .venv/bin/python scripts/build_catalog.py --from-index --check
    .venv/bin/python scripts/build_catalog.py --from-index --workers 4

Reads storage config from the environment (``SVR_STORAGE`` etc, same as
the API) and the subscription secret from ``SVR_MANGAPLUS_SECRET`` or
``--secret-file``. Without an entitled secret it still works, but only
for the free chapters — locked ones are skipped and logged.

Idempotent and resumable: a chapter already in the catalog is skipped, so
re-running after an interruption only fetches what is missing. ``--limit``
caps chapters per title, for a quick trial run.

Chapters download ``--workers`` at a time (default 4); within each, pages
already fetch concurrently, so raising this multiplies load on the source
by roughly ``workers × 6``. Each worker holds its own client — a client's
curl handle is not thread-safe — all sharing the one entitled secret.

This is a long, one-off job that spends your subscription and bandwidth —
run it yourself; it is not part of the deployed services.
"""

from __future__ import annotations

import argparse
import logging
import sys
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

from svr_api import catalog
from svr_api.config import get_settings
from svr_api.storage import Storage, build_storage

from svr.download import mangaplus
from svr.download.base import SourceError
from svr.download.mangaplus import MangaPlusClient, viewer_url
from svr.download.mangaplus.client import ChapterRef

logger = logging.getLogger("build_catalog")

# One MangaPlusClient per worker thread. A client wraps a single curl
# handle that is not safe to drive from several threads at once, so each
# thread gets its own — all sharing the one entitled secret, so none
# re-registers and all keep the subscription.
_thread_local = threading.local()


def _worker_client(secret: str | None, language: str) -> MangaPlusClient:
    client = getattr(_thread_local, "client", None)
    if client is None:
        client = MangaPlusClient(language=language, secret=secret)
        _thread_local.client = client
    return client


def _chapter_record(chapter: ChapterRef, archived: bool) -> dict:
    return {
        "chapter_id": chapter.chapter_id,
        "name": chapter.name,
        "chapter": mangaplus.normalize_chapter_name(chapter.name),
        "sub_title": chapter.sub_title,
        "thumbnail_url": chapter.thumbnail_url,
        "archived": archived,
    }


def _expand_languages(client: MangaPlusClient, title_ids: list[int]) -> list[int]:
    """Add every sibling-language title MangaPlus lists for each id.

    Each language is a separate title with its own chapters, so this just
    grows the work list. Order is preserved and duplicates removed, so the
    English titles are still built first and a title named twice (e.g. one
    given explicitly and reached again as another's sibling) is built once.
    """
    expanded: list[int] = []
    seen: set[int] = set()
    for title_id in title_ids:
        try:
            detail = client.title_detail(title_id)
        except SourceError as e:
            print(f"  {title_id}: cannot read languages — {e}", file=sys.stderr)
            variants = [title_id]
        else:
            variants = [lt.title_id for lt in detail.language_titles] or [title_id]
            codes = ", ".join(f"{lt.language}={lt.title_id}" for lt in detail.language_titles)
            print(f"  {title_id} languages: {codes or '(none listed)'}")
        for tid in [title_id, *variants]:
            if tid not in seen:
                seen.add(tid)
                expanded.append(tid)
    return expanded


def _archive_chapter(
    storage: Storage,
    secret: str | None,
    language: str,
    chapter: ChapterRef,
    delay: float,
) -> tuple[int, str, object]:
    """Archive one chapter. Returns (chapter_id, outcome, detail).

    Outcomes: ``"skip"`` (already present), ``"done"`` (page count in
    detail), ``"error"`` (message in detail). Runs on a worker thread —
    it must not print or touch shared state beyond ``storage`` (boto3 is
    thread-safe) and its own per-thread client.
    """
    cid = chapter.chapter_id
    if catalog.has_chapter(storage, cid):
        return cid, "skip", None
    try:
        with tempfile.TemporaryDirectory(prefix="catalog-") as tmp:
            pages_dir = Path(tmp) / "pages"
            client = _worker_client(secret, language)
            meta = mangaplus.download_chapter(
                viewer_url(cid), pages_dir, delay=delay, client=client
            )
            catalog.store_chapter(storage, cid, pages_dir, meta, viewer_url(cid))
        return cid, "done", meta.page_count
    except SourceError as e:
        return cid, "error", str(e)


def _report(done: int, total: int, name: str, outcome: str, detail: object) -> None:
    if outcome == "skip":
        print(f"  [{done}/{total}] {name}: already archived")
    elif outcome == "done":
        print(f"  [{done}/{total}] {name}: {detail} pages ✓")
    else:
        print(f"  [{done}/{total}] {name}: SKIPPED — {detail}")


# MangaPlus will not grow these. ``--from-index`` skips them unless
# ``--all-statuses`` is set; hiatus / unknown / ongoing still refresh.
_FINISHED_STATUSES = frozenset({"completed", "one-shot"})


def _select_from_index(
    index: list[dict], *, all_statuses: bool
) -> tuple[list[int], int]:
    """Title ids to refresh, plus how many finished ones were skipped."""
    chosen: list[int] = []
    skipped = 0
    seen: set[int] = set()
    for entry in index:
        tid = int(entry["title_id"])
        if tid in seen:
            continue
        seen.add(tid)
        status = entry.get("status") or "unknown"
        if not all_statuses and status in _FINISHED_STATUSES:
            skipped += 1
            continue
        chosen.append(tid)
    return chosen, skipped


def _index_entry(record: dict, archived: int) -> dict:
    return {
        "title_id": record["title_id"],
        "name": record["name"],
        "author": record["author"],
        "portrait_image_url": record["portrait_image_url"],
        "chapter_count": len(record["chapters"]),
        "archived_count": archived,
        "status": record["status"],
        "downloaded_at": record["downloaded_at"],
    }


def build_title(
    storage: Storage,
    client: MangaPlusClient,
    title_id: int,
    *,
    limit: int | None,
    delay: float,
    workers: int,
    download: bool,
) -> dict:
    """Archive one title's chapters and write its catalog record.

    Public because ``download_remaining.py`` drives it over a list of
    titles; returns the stored record (chapters, status, dates) so a
    caller can update its own bookkeeping.

    ``download=False`` (``--check``) rewrites the catalog from the live
    MangaPlus chapter list and marks each chapter archived or not, but
    does not fetch anything.
    """
    detail = client.title_detail(title_id)
    chapters = detail.chapters[:limit] if limit else detail.chapters
    cap = f" (capped from {len(detail.chapters)})" if limit else ""
    present = {c.chapter_id: catalog.has_chapter(storage, c.chapter_id) for c in chapters}
    to_fetch = [c for c in chapters if not present[c.chapter_id]]
    already = len(chapters) - len(to_fetch)

    if download:
        print(
            f"\n== {detail.title.name!r} ({title_id}) — {len(chapters)} chapters{cap}"
            f"  [{workers} in parallel]"
        )
        if already:
            print(f"  {already} already archived, {len(to_fetch)} to fetch")
        archived = dict(present)
        if to_fetch:
            secret = client.ensure_secret()  # shared by every worker's client
            names = {c.chapter_id: c.name for c in to_fetch}
            total = len(to_fetch)
            done = 0
            # Results are consumed on the main thread as they complete, so
            # printing and the counters need no lock.
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="catalog") as pool:
                futures = [
                    pool.submit(
                        _archive_chapter, storage, secret, client.language, ch, delay
                    )
                    for ch in to_fetch
                ]
                for future in as_completed(futures):
                    cid, outcome, info = future.result()
                    done += 1
                    archived[cid] = outcome != "error"
                    _report(done, total, names[cid], outcome, info)
    else:
        missing = len(to_fetch)
        if missing:
            print(
                f"\n== {detail.title.name!r} ({title_id}) — "
                f"{len(chapters)} chapters, {missing} missing{cap}"
            )
            for chapter in to_fetch:
                extra = f"  {chapter.sub_title}" if chapter.sub_title else ""
                print(f"    {chapter.name}{extra}")
        else:
            print(
                f"\n== {detail.title.name!r} ({title_id}) — "
                f"{len(chapters)} chapters, all archived{cap}"
            )
        archived = dict(present)

    # Preserve the first-download date across re-runs; only stamp it once.
    existing = catalog.read_title(storage, title_id) or {}
    downloaded_at = existing.get("downloaded_at") or _now_iso()

    record = {
        "title_id": detail.title.title_id,
        "name": detail.title.name,
        "author": detail.title.author,
        "language": detail.title.language,
        "portrait_image_url": detail.title.portrait_image_url,
        "overview": detail.overview,
        "region_code": detail.region_code,
        # Publishing status from MangaPlus: ongoing / completed / hiatus /
        # one-shot. Worth recording because it decides whether this title
        # ever needs re-running: a completed series is done, an ongoing one
        # grows new chapters.
        "status": detail.status,
        "downloaded_at": downloaded_at,
        "updated_at": _now_iso(),
        "chapters": [_chapter_record(c, archived.get(c.chapter_id, False))
                     for c in detail.chapters],
    }
    catalog.write_title(storage, record)
    return record


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--title", type=int, action="append", dest="titles", default=[],
        help="MangaPlus title id (repeatable)",
    )
    parser.add_argument(
        "--from-index", action="store_true",
        help="Refresh titles already in the catalog index (picks up new chapters)",
    )
    parser.add_argument(
        "--all-statuses", action="store_true",
        help="With --from-index, also refresh completed and one-shot titles",
    )
    parser.add_argument(
        "--check", action="store_true",
        help="Rewrite catalog metadata and list missing chapters; do not download",
    )
    parser.add_argument(
        "--secret-file", type=argparse.FileType("r"),
        help="Read the subscription secret from a file (else SVR_MANGAPLUS_SECRET)",
    )
    parser.add_argument(
        "--all-languages", action="store_true",
        help="Also archive every other language MangaPlus publishes each title in",
    )
    parser.add_argument(
        "--limit", type=int, help="Cap chapters per title (for a trial run)"
    )
    parser.add_argument(
        "--delay", type=float, default=0.3,
        help="Minimum seconds between page-request starts, per chapter (default: %(default)s)",
    )
    parser.add_argument(
        "--workers", type=int, default=4,
        help="Chapters downloaded in parallel (default: %(default)s). Each still "
             "fetches its pages concurrently, so total load is roughly workers×6.",
    )
    args = parser.parse_args(argv)
    if args.workers < 1:
        parser.error("--workers must be at least 1")
    if args.all_statuses and not args.from_index:
        parser.error("--all-statuses requires --from-index")
    if not args.titles and not args.from_index:
        parser.error("pass --title or --from-index")

    settings = get_settings()
    storage = build_storage(settings)
    print(f"storage: {settings.storage} prefix={settings.storage_prefix!r}")

    secret = None
    if args.secret_file:
        secret = args.secret_file.read().strip()
    client = MangaPlusClient(language=settings.mangaplus_language, secret=secret)
    if not (secret or client._secret):  # noqa: SLF001 — startup sanity check only
        print(
            "warning: no SVR_MANGAPLUS_SECRET — only free chapters will archive",
            file=sys.stderr,
        )

    index: list[dict] = catalog.read_index(storage)
    by_id = {int(t["title_id"]): t for t in index}

    title_ids: list[int] = list(args.titles)
    if args.from_index:
        from_index, skipped = _select_from_index(
            index, all_statuses=args.all_statuses
        )
        extra = f" (skipped {skipped} completed/one-shot)" if skipped else ""
        print(f"from index: {len(from_index)} titles{extra}")
        seen = set(title_ids)
        for tid in from_index:
            if tid not in seen:
                seen.add(tid)
                title_ids.append(tid)

    if not title_ids:
        print("nothing to refresh")
        client.close()
        return 0

    if args.all_languages:
        title_ids = _expand_languages(client, title_ids)

    touched: list[int] = []
    failed = 0
    try:
        for title_id in title_ids:
            try:
                record = build_title(
                    storage, client, title_id,
                    limit=args.limit, delay=args.delay, workers=args.workers,
                    download=not args.check,
                )
            except Exception as e:  # one bad title must not stop the rest
                failed += 1
                print(f"  FAILED — {type(e).__name__}: {e}")
                continue
            done = sum(1 for c in record["chapters"] if c["archived"])
            by_id[record["title_id"]] = _index_entry(record, done)
            touched.append(record["title_id"])
    finally:
        # Persist the index even if a later title fails, so a resumed run
        # sees the progress already made.
        catalog.write_index(storage, list(by_id.values()))
        client.close()

    print("\n== catalog index updated")
    gaps = 0
    for tid in touched:
        entry = by_id[tid]
        archived, total = entry["archived_count"], entry["chapter_count"]
        if archived < total:
            gaps += 1
        print(f"  {entry['name']}: {archived}/{total}")
    if args.check:
        print(
            f"\n== check: {gaps} titles with gaps, "
            f"{len(touched) - gaps} up to date, {failed} failed"
        )
    elif failed:
        print(f"\n== {failed} titles failed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
