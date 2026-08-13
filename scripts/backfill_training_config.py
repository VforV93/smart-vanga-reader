"""Retroactively write ``training_config.json`` for existing checkpoints.

The trainer's ``_save`` now co-locates a training_config.json next to
every checkpoint. For the three runs trained BEFORE that landed
(magi-v2-ultra-v1, magi-v2-ultra-merged-v1, magi-v2-ultra-merged-v2)
we backfill by pulling the wandb config down and writing the same
JSON structure into each checkpoint dir.

Layout expected: one arg per run, ``<checkpoints_root>=<wandb_run_id>``.
The script fetches ``<entity>/<project>/<run_id>`` from wandb, iterates
every ``step-*`` and ``final`` subdirectory under the checkpoints root,
and writes ``training_config.json`` unless one already exists (unless
``--overwrite``).

Idempotent + safe to re-run.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path


def _fetch_wandb_run(entity: str, project: str, run_id: str):
    """Return an initialised ``wandb.apis.public.Run`` for the given id."""
    import wandb  # local import — this script is a one-off with heavy deps

    api = wandb.Api()
    return api.run(f"{entity}/{project}/{run_id}")


def _build_payload(run, checkpoint_dir: Path, step_hint: int | None) -> dict:
    """Assemble the training_config.json payload from a wandb Run."""
    cfg = dict(run.config)  # wandb config dict, top-level keys: model/train/data/family/…
    # wandb sometimes wraps values as {"value": ..., "desc": ...} — flatten.
    def _unwrap(v):
        if isinstance(v, dict) and set(v.keys()) == {"value", "desc"}:
            return v["value"]
        return v
    cfg = {k: _unwrap(v) for k, v in cfg.items()}

    payload: dict = {
        "family": cfg.get("family", "magi_v2_ultra"),
        "checkpoint_name": checkpoint_dir.name,
        "global_step": step_hint,
        "saved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "backfilled_from_wandb": True,
        "wandb": {
            "project": run.project,
            "entity": run.entity,
            "run_id": run.id,
            "run_name": run.name,
            "url": run.url,
        },
    }
    for section in ("model", "train", "data"):
        if section in cfg:
            payload[section] = cfg[section]
    return payload


def _parse_step(name: str) -> int | None:
    if name.startswith("step-"):
        try:
            return int(name.removeprefix("step-"))
        except ValueError:
            return None
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--run", action="append", required=True,
        help="'<checkpoints_root>=<wandb_run_id>' pair. Repeatable. "
             "Example: --run models/finetune/magi-v2-ultra-v1=zl549vzb",
    )
    parser.add_argument("--wandb-entity", default="filippolobue93-protolabs")
    parser.add_argument("--wandb-project", default="smart-vanga-reader")
    parser.add_argument("--overwrite", action="store_true",
                        help="Rewrite training_config.json even if one already exists.")
    args = parser.parse_args()

    total_written = 0
    total_skipped = 0
    for spec in args.run:
        if "=" not in spec:
            raise SystemExit(f"--run expects '<root>=<run_id>', got {spec!r}")
        root_str, _, run_id = spec.partition("=")
        root = Path(root_str)
        if not root.is_dir():
            print(f"[warn] {root}: not a directory — skipping")
            continue

        print(f"\n== {root} (wandb run {run_id}) ==")
        run = _fetch_wandb_run(args.wandb_entity, args.wandb_project, run_id)
        print(f"  wandb run: {run.name}  url: {run.url}")

        for ckpt in sorted(root.iterdir()):
            if not ckpt.is_dir():
                continue
            target = ckpt / "training_config.json"
            if target.exists() and not args.overwrite:
                print(f"  skip {ckpt.name} (has training_config.json)")
                total_skipped += 1
                continue
            step_hint = _parse_step(ckpt.name)
            payload = _build_payload(run, ckpt, step_hint)
            target.write_text(json.dumps(payload, indent=2))
            print(f"  wrote {target}")
            total_written += 1

    print(f"\ntotal: wrote {total_written}, skipped {total_skipped}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
