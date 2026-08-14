"""Publish a fine-tuned checkpoint to object storage.

``models/`` is git-ignored, so a checkpoint exists only on the machine
that trained it. A deployed worker fetches it from Spaces instead — this
is the one-time push that puts it there.

    python scripts/upload_model.py \\
        --name magi_v2_ultra \\
        --revision step-12000 \\
        --source-dir models/finetune/magi-v2-ultra-merged-v2/step-12000

Objects land at ``models/{name}/{revision}/…`` with **no environment
prefix**: a checkpoint is immutable and identified by its revision, so
one copy serves dev and prod. ``--name`` should match ``SVR_DETECTOR``
and ``--revision`` should match ``SVR_MODEL_REVISION`` on the worker,
which is how it finds these files.

Credentials come from ``apps/api/.env`` (or the environment), the same
place the services read them.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from svr_api.config import Settings
from svr_api.storage import build_storage

from svr.core.paths import REPO_ROOT

sys.path.insert(0, str(REPO_ROOT / "apps" / "worker"))
from svr_worker.weights import weights_prefix  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--name", required=True, help="Detector name, e.g. magi_v2_ultra")
    parser.add_argument("--revision", required=True, help="e.g. step-12000")
    parser.add_argument("--source-dir", required=True, type=Path)
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="List what would be uploaded without writing anything.",
    )
    args = parser.parse_args()

    source: Path = args.source_dir
    if not source.is_dir():
        print(f"error: {source} is not a directory", file=sys.stderr)
        return 2

    files = sorted(p for p in source.rglob("*") if p.is_file())
    if not files:
        print(f"error: {source} contains no files", file=sys.stderr)
        return 2

    settings = Settings(_env_file=REPO_ROOT / "apps" / "api" / ".env")
    if settings.storage != "spaces":
        print(
            "error: SVR_STORAGE is 'local' — set it to 'spaces' (or export it "
            "for this command) so the checkpoint goes somewhere a deployed "
            "worker can reach.",
            file=sys.stderr,
        )
        return 2

    # prefix="" — checkpoints are shared across environments, not scoped
    # to dev/ or prod/ the way job artifacts are.
    storage = build_storage(settings, prefix="")
    prefix = weights_prefix(args.name, args.revision)
    total = sum(p.stat().st_size for p in files)

    print(f"source  {source}")
    print(f"target  {settings.spaces_bucket}/{prefix}")
    print(f"files   {len(files)} ({total / 1e6:.1f} MB)\n")

    for path in files:
        key = f"{prefix}{path.relative_to(source).as_posix()}"
        size = path.stat().st_size
        if args.dry_run:
            print(f"  would upload {key}  ({size / 1e6:.1f} MB)")
            continue
        print(f"  uploading    {key}  ({size / 1e6:.1f} MB)", flush=True)
        storage.put_file(key, path)

    if args.dry_run:
        print("\ndry run — nothing written")
        return 0

    # Read back rather than trusting the writes: a worker that boots into
    # a partial checkpoint fails deep inside a model load, where the
    # cause is far from obvious.
    uploaded = sorted(storage.list_prefix(prefix))
    expected = sorted(
        f"{prefix}{p.relative_to(source).as_posix()}" for p in files
    )
    if uploaded != expected:
        missing = set(expected) - set(uploaded)
        print(f"\nERROR: verification failed, {len(missing)} missing:", file=sys.stderr)
        for key in sorted(missing):
            print(f"  {key}", file=sys.stderr)
        return 1

    print(f"\nverified {len(uploaded)} objects at {prefix}")
    print(
        "\nPoint a worker at it with:\n"
        f"  SVR_MODEL_SOURCE=spaces\n"
        f"  SVR_DETECTOR={args.name}\n"
        f"  SVR_MODEL_REVISION={args.revision}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
