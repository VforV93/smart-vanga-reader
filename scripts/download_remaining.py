"""Work through a remaining-titles list, building each and pruning as it goes.

Drives :mod:`build_catalog` over a JSON list of series still to archive
(``[{"title_id": ..., "name": ..., ...}, ...]``). For each entry it runs
the same per-title build the standalone script does — parallel chapters
via ``--workers`` and all — and, once a title is fully archived, removes
it from the list.

    set -a; source apps/api/.env; set +a
    .venv/bin/python scripts/download_remaining.py \
        --secret-file data/mp_secret.txt --workers 4

The list is the source of truth for what is left, so it is rewritten
atomically after every title: interrupt at any point and the file names
exactly what still needs doing. A title is dropped only when *all* its
chapters archived — a partial one stays, and re-running resumes it
cheaply (already-stored chapters are skipped).

Storage and the entitled client are set up once and reused across every
title, so there is no per-title startup cost over a long run.

To pick up chapters added to titles *already* in the catalog, use
``scripts/build_catalog.py --from-index`` instead — this list only names
series that have not finished archiving yet.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

# scripts/ is on sys.path when this runs, so the sibling script imports.
import build_catalog
from svr_api import catalog
from svr_api.config import get_settings
from svr_api.storage import Storage, build_storage

from svr.download.mangaplus import MangaPlusClient

DEFAULT_LIST = "data/mangaplus_eng_titles_detailed_without_already_downloaded.json"


def _load(path: Path) -> list[dict]:
    return json.loads(path.read_text())


def _save(path: Path, entries: list[dict]) -> None:
    """Rewrite the list atomically — a crash mid-write must not truncate it."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(entries, ensure_ascii=False, indent=2))
    os.replace(tmp, path)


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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--list", type=Path, default=Path(DEFAULT_LIST),
        help="JSON list of remaining titles (default: %(default)s)",
    )
    parser.add_argument(
        "--secret-file", type=argparse.FileType("r"),
        help="Subscription secret file (else SVR_MANGAPLUS_SECRET)",
    )
    parser.add_argument("--workers", type=int, default=4,
                        help="Chapters in parallel per title (default: %(default)s)")
    parser.add_argument("--delay", type=float, default=0.3,
                        help="Seconds between page-request starts, per chapter")
    parser.add_argument("--limit-titles", type=int,
                        help="Stop after this many titles (for a trial run)")
    args = parser.parse_args(argv)
    if args.workers < 1:
        parser.error("--workers must be at least 1")

    settings = get_settings()
    storage: Storage = build_storage(settings)
    print(f"storage: {settings.storage} prefix={settings.storage_prefix!r}")

    secret = args.secret_file.read().strip() if args.secret_file else None
    client = MangaPlusClient(language=settings.mangaplus_language, secret=secret)
    if not (secret or client._secret):  # noqa: SLF001 — startup sanity check
        print("warning: no subscription secret — only free chapters will archive",
              file=sys.stderr)

    remaining = _load(args.list)
    by_id = {t["title_id"]: t for t in catalog.read_index(storage)}
    todo = list(remaining)  # fixed snapshot to iterate and count against
    print(f"remaining titles: {len(todo)}")

    completed = partial = failed = 0
    stuck: list[str] = []
    try:
        for i, entry in enumerate(todo, 1):
            tid = entry["title_id"]
            name = entry.get("name", str(tid))
            print(f"\n[{i}/{len(todo)}] title {tid}  {name}")
            try:
                record = build_catalog.build_title(
                    storage, client, tid,
                    limit=None, delay=args.delay, workers=args.workers,
                    download=True,
                )
            except Exception as e:  # keep going; a bad title must not stop the run
                failed += 1
                print(f"  FAILED — {type(e).__name__}: {e}  (kept in list)")
                continue

            total = len(record["chapters"])
            archived = sum(1 for c in record["chapters"] if c["archived"])
            by_id[tid] = _index_entry(record, archived)
            catalog.write_index(storage, list(by_id.values()))

            if total > 0 and archived == total:
                completed += 1
                remaining = [e for e in remaining if e["title_id"] != tid]
                _save(args.list, remaining)
                print(f"  complete: {archived}/{total} — removed from list")
            else:
                partial += 1
                stuck.append(f"{name} ({archived}/{total})")
                print(f"  partial: {archived}/{total} — kept for next run")

            if args.limit_titles and (completed + partial + failed) >= args.limit_titles:
                print("\nreached --limit-titles, stopping")
                break
    finally:
        client.close()

    print(
        f"\n== done: {completed} completed, {partial} partial, {failed} failed"
        f"  |  {len(remaining)} titles still remaining"
    )
    if stuck:
        print("  incomplete (kept for a later run):")
        for s in stuck:
            print(f"    {s}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
