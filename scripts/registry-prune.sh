#!/usr/bin/env bash
#
# Keep the N most recent versions per DOCR repository; delete the rest.
#
#     ./scripts/registry-prune.sh                  # dry run, keep 3
#     ./scripts/registry-prune.sh --keep 3 --apply
#     ./scripts/registry-prune.sh --keep 1 --apply --gc    # fresh start
#
# DRY RUN BY DEFAULT. Nothing is deleted without --apply.
#
# WHAT A "VERSION" ACTUALLY IS
# ----------------------------
# `docker buildx build --push` does not upload one manifest per build. It
# uploads an OCI *index* (~4 kB, this is what carries the tag) which
# references two things:
#
#   index  main-a49c150  (4 kB, tagged)
#     ├── image manifest        (the real content — 21 MB web, 467 MB worker)
#     └── attestation manifest  (~2 kB, untagged, buildx provenance)
#
# That is why `web` shows 15 manifests for 8 tags, and why deleting an
# untagged manifest directly fails with:
#
#   one or more manifests requested for deletion are referenced by
#   other manifests and cannot be deleted
#
# You were trying to delete a child while its parent index still existed.
# The order has to be parent-then-child, which is what this script does:
# pass 1 deletes the tagged indexes, pass 2 deletes whatever that leaves
# unreferenced.
#
# WHY DELETING OLD TAGS MAY FREE ALMOST NOTHING
# ---------------------------------------------
# The big image manifest is shared by every index whose content did not
# change. Seven `web` tags all point at the same 21 MB image, so deleting
# six of them frees ~6 kB each, not 21 MB. Space is only reclaimed once
# the LAST index referencing an image is gone. Repos whose content really
# changes per build (api, worker) are where retention actually matters.
#
# Deletion also does not free space by itself — DOCR reclaims on garbage
# collection. Use --gc, or run `doctl registry garbage-collection start`.

set -euo pipefail

APP_NAME="${SVR_APP_NAME:-smart-vanga-reader}"
REPOS="${SVR_REPOS:-api web worker}"

KEEP=3
APPLY=0
RUN_GC=0

die()  { printf '\033[31merror:\033[0m %s\n' "$*" >&2; exit 1; }
info() { printf '\033[36m==>\033[0m %s\n' "$*"; }
head2(){ printf '\n\033[1m%s\033[0m\n' "$*"; }

usage() {
  cat <<'EOF'
Keep the N most recent versions per DOCR repository; delete the rest.

Usage: ./scripts/registry-prune.sh [--keep N] [--apply] [--gc]

  --keep N   Versions to retain per repository (default 3).
  --apply    Actually delete. Without this the script only reports.
  --gc       Start garbage collection afterwards — this is what turns
             deleted manifests back into free space.
  -h, --help This message.

Always protected, regardless of --keep:
  * every tag the LIVE App Platform app is currently running
  * the `latest` tag

So --keep 1 leaves exactly what is deployed, and can never delete the
image the running app would need on its next restart.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --keep)    KEEP="${2:-}"; [[ "$KEEP" =~ ^[0-9]+$ ]] || die "--keep needs a number"; shift 2 ;;
    --apply)   APPLY=1; shift ;;
    --gc)      RUN_GC=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *)         die "unknown argument: $1 (try --help)" ;;
  esac
done

for bin in doctl jq; do
  command -v "$bin" >/dev/null || die "$bin is not installed"
done

# ── Protected tags ───────────────────────────────────────────────────────
# The tags the live app runs must survive any --keep value: App Platform
# re-pulls on restart, so deleting the running image turns the next
# restart into a crash loop that no rollback can fix.

APP_ID="${SVR_APP_ID:-}"
if [[ -z "$APP_ID" ]]; then
  APP_ID="$(doctl apps list --no-header --format ID,Spec.Name \
            | awk -v n="$APP_NAME" '$2 == n { print $1 }')"
fi

if [[ -n "$APP_ID" ]]; then
  LIVE_TAGS="$(doctl apps spec get "$APP_ID" --format json \
               | jq -r '[(.services[]?,.workers[]?)|.image.tag] | unique | join(" ")')"
else
  # Better to prune nothing than to prune blind.
  die "no app named '$APP_NAME' visible — cannot determine which tags are live"
fi

PROTECTED_JSON="$(jq -cn --arg t "$LIVE_TAGS latest" '$t | split(" ") | map(select(length>0)) | unique')"

info "app          $APP_NAME ($APP_ID)"
info "live tags    $LIVE_TAGS"
info "protected    $(jq -r 'join(", ")' <<<"$PROTECTED_JSON")"
info "keep         $KEEP newest version(s) per repository"
info "mode         $([[ $APPLY -eq 1 ]] && echo 'APPLY — deletions are permanent' || echo 'dry run (pass --apply to delete)')"

# ── Plan ─────────────────────────────────────────────────────────────────
# Computed entirely from the manifest graph:
#   indexes  = tagged manifests, newest first; drop all but $KEEP + protected
#   orphans  = untagged manifests left with no surviving parent
#
# `.blobs` is what exposes the parent->child edges; a manifest listed in
# another manifest's blobs is a child of it.

PLAN_JQ='
  . as $all
  | ($all | map(select(((.tags // []) | length) > 0)) | sort_by(.updated_at) | reverse) as $tagged
  | ($tagged | map(select((.tags // []) | any(. as $t | $protected | index($t) != null)))) as $prot
  | (($tagged[0:$keep] + $prot) | map(.digest) | unique) as $keepdigests
  | ($tagged | map(select((.digest as $d | $keepdigests | index($d)) == null))) as $delidx
  | ($delidx | map(.digest)) as $deldigests
  | ($all
      | map(select(((.tags // []) | length) == 0))
      | map(select(
          . as $u
          | ($all
             | map(select(.digest != $u.digest
                          and (((.blobs // []) | map(.digest)) | index($u.digest) != null)))
             | map(.digest)) as $parents
          # `. as $p` first is load-bearing: in `$deldigests | index(.)`
          # the pipe rebinds `.` to $deldigests, so the unbound form
          # silently matches nothing and every child looks orphaned —
          # including the image the live tag still points at.
          | ($parents | length) == 0
            or (($parents | map(select(. as $p | ($deldigests | index($p)) == null))) | length) == 0
        ))
    ) as $orphans
  | {
      keep:    ($tagged | map(select((.digest as $d | $keepdigests | index($d)) != null))
                        | map({digest, tags, bytes: .compressed_size_bytes})),
      indexes: ($delidx  | map({digest, tags, bytes: .compressed_size_bytes})),
      orphans: ($orphans | map({digest, tags: (.tags // []), bytes: .compressed_size_bytes})),
      freed:   (($delidx + $orphans) | map(.compressed_size_bytes) | add // 0)
    }
'

human() { jq -rn --argjson b "$1" '
  if $b >= 1073741824 then "\($b / 1073741824 * 100 | round / 100) GB"
  elif $b >= 1048576  then "\($b / 1048576 * 100 | round / 100) MB"
  elif $b >= 1024     then "\($b / 1024 * 100 | round / 100) KB"
  else "\($b) B" end'; }

total_freed=0
declare_delete_count=0
# Collected as newline-separated "repo<TAB>digest" so pass 1 and pass 2
# stay ordered across all repos.
INDEX_DELETES=""
ORPHAN_DELETES=""

for repo in $REPOS; do
  manifests="$(doctl registry repository list-manifests "$repo" -o json 2>/dev/null || echo '[]')"
  [[ "$(jq 'length' <<<"$manifests")" -gt 0 ]] || { info "$repo: empty, skipping"; continue; }

  plan="$(jq --argjson protected "$PROTECTED_JSON" --argjson keep "$KEEP" "$PLAN_JQ" <<<"$manifests")"

  head2 "$repo"
  jq -r '.keep[]    | "  KEEP    \(.digest[7:19])  \(.tags | join(","))"'                <<<"$plan"
  jq -r '.indexes[] | "  DELETE  \(.digest[7:19])  \(.tags | join(","))"'                <<<"$plan"
  jq -r '.orphans[] | "  DELETE  \(.digest[7:19])  (untagged, \(.bytes) B — orphaned)"'  <<<"$plan"

  freed="$(jq -r '.freed' <<<"$plan")"
  n="$(jq -r '(.indexes | length) + (.orphans | length)' <<<"$plan")"
  total_freed=$((total_freed + freed))
  declare_delete_count=$((declare_delete_count + n))
  [[ "$n" -eq 0 ]] && printf '  nothing to prune\n'

  while IFS= read -r d; do [[ -n "$d" ]] && INDEX_DELETES="$INDEX_DELETES$repo	$d
"; done < <(jq -r '.indexes[].digest' <<<"$plan")
  while IFS= read -r d; do [[ -n "$d" ]] && ORPHAN_DELETES="$ORPHAN_DELETES$repo	$d
"; done < <(jq -r '.orphans[].digest' <<<"$plan")
done

head2 "Summary"
printf '  %s manifests to delete, ~%s reclaimable\n' \
  "$declare_delete_count" "$(human "$total_freed")"

if [[ $declare_delete_count -eq 0 ]]; then
  info "nothing to do"
  exit 0
fi

if [[ $APPLY -eq 0 ]]; then
  printf '\n'
  info "dry run — nothing deleted. Re-run with --apply (add --gc to reclaim space)."
  exit 0
fi

printf '\n'
read -r -p "Permanently delete $declare_delete_count manifests? [y/N] " reply
[[ "$reply" =~ ^[Yy]$ ]] || { info "aborted"; exit 1; }

# ── Pass 1: tagged indexes (parents) ─────────────────────────────────────
head2 "Deleting indexes"
while IFS=$'\t' read -r repo digest; do
  [[ -n "${repo:-}" && -n "${digest:-}" ]] || continue
  printf '  %s  %s\n' "$repo" "${digest:7:12}"
  doctl registry repository delete-manifest "$repo" "$digest" --force
done <<<"$INDEX_DELETES"

# ── Pass 2: children left unreferenced ───────────────────────────────────
# Only reachable now that the parents are gone; attempted earlier this is
# exactly the "referenced by other manifests" failure.
head2 "Deleting orphaned children"
while IFS=$'\t' read -r repo digest; do
  [[ -n "${repo:-}" && -n "${digest:-}" ]] || continue
  printf '  %s  %s\n' "$repo" "${digest:7:12}"
  doctl registry repository delete-manifest "$repo" "$digest" --force || \
    printf '    still referenced — leaving it for the next run\n'
done <<<"$ORPHAN_DELETES"

# ── Reclaim ──────────────────────────────────────────────────────────────
if [[ $RUN_GC -eq 1 ]]; then
  head2 "Garbage collection"
  # Deletion only unlinks; GC is what returns bytes to the quota.
  doctl registry garbage-collection start --force
  info "started — watch it with: doctl registry garbage-collection get-active"
else
  printf '\n'
  info "deleted, but space is NOT reclaimed until garbage collection runs:"
  info "  doctl registry garbage-collection start"
fi
