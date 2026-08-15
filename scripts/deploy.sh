#!/usr/bin/env bash
#
# Deploy one, two, or all three components to DigitalOcean App Platform.
#
#     ./scripts/deploy.sh api                 # build, push, roll out just the API
#     ./scripts/deploy.sh web worker          # two components, ONE rollout
#     ./scripts/deploy.sh all                 # everything (default)
#     ./scripts/deploy.sh api --tag main-bacf8a4 --yes    # rollback, no rebuild
#
# WHY THIS EXISTS RATHER THAN `doctl apps update --spec .do/app.yaml`
# ------------------------------------------------------------------
# The committed .do/app.yaml carries `value: REPLACE_ME` for the three
# secrets. Applying that file to the LIVE app overwrites SVR_SPACES_KEY,
# SVR_SPACES_SECRET and SVR_INTERNAL_TOKEN with the literal string
# "REPLACE_ME" — the API then refuses to boot and the worker 401s on
# every claim. The committed spec is for `doctl apps create` and for
# reading; it is not safe to push at a running app.
#
# So this script never sends the committed file. It fetches the LIVE spec
# as JSON — where App Platform returns secrets as `EV[1:...]` ciphertext
# it can decrypt back — patches only the image tags, and sends that back.
# Secrets round-trip untouched because they are never in plaintext here.
#
# (The YAML form of the same spec omits secret values entirely, which is
# why this uses --format json. Verified against the live app.)
#
# Pushing to the registry alone does NOT deploy: the app spec pins an
# immutable `main-<sha>` tag, so a new image sits in DOCR unreferenced
# until something repoints the spec. That repoint is this script's job.
# See docs/deployment.md § "Push-to-deploy" for the auto-deploy
# alternative and why sha pinning was kept instead.

set -euo pipefail

APP_NAME="${SVR_APP_NAME:-smart-vanga-reader}"
REGISTRY="${REGISTRY:-registry.digitalocean.com/smart-vanga-reader}"

# CLI component name -> Dockerfile. A function rather than an
# associative array because macOS ships bash 3.2, which has neither
# `declare -A` nor `mapfile`; nothing below may use them either.
#
# The component name doubles as the DOCR repository name. The worker's
# App Platform component is called `ml-worker` while its repository is
# `worker`; the spec patch keys off the repository, so that mismatch
# never matters here.
dockerfile_for() {
  case "$1" in
    api)    echo "apps/api/Dockerfile" ;;
    web)    echo "apps/web/Dockerfile" ;;
    worker) echo "apps/worker/Dockerfile" ;;
    *)      die "no Dockerfile mapped for component '$1'" ;;
  esac
}

BUILD=1
WAIT=1
DRY_RUN=0
ASSUME_YES=0
TAG=""
COMPONENTS=()

die() { printf '\033[31merror:\033[0m %s\n' "$*" >&2; exit 1; }
info() { printf '\033[36m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[33mwarning:\033[0m %s\n' "$*" >&2; }

usage() {
  sed -n '3,8p' "$0" | sed 's/^# \{0,1\}//'
  cat <<'EOF'

Components: api, web, worker, all (default: all)

Flags:
  --tag TAG     Deploy an image tag that is already in DOCR. Implies
                --no-build. This is how you roll back.
  --no-build    Skip build+push; only repoint the app at --tag (or at the
                current commit's tag, which must already exist).
  --no-wait     Return as soon as the deployment is accepted.
  --dry-run     Print every step without building, pushing, or deploying.
  -y, --yes     Do not prompt for confirmation.
  -h, --help    This message.

Environment:
  SVR_APP_ID    Skip the app lookup by name.
  SVR_APP_NAME  App Platform app name (default: smart-vanga-reader).
  REGISTRY      DOCR base (default: registry.digitalocean.com/smart-vanga-reader).
EOF
}

# ── Arguments ────────────────────────────────────────────────────────────

while [[ $# -gt 0 ]]; do
  case "$1" in
    api|web|worker) COMPONENTS+=("$1"); shift ;;
    all)            COMPONENTS=(api web worker); shift ;;
    --tag)          TAG="${2:-}"; [[ -n "$TAG" ]] || die "--tag needs a value"; BUILD=0; shift 2 ;;
    --no-build)     BUILD=0; shift ;;
    --no-wait)      WAIT=0; shift ;;
    --dry-run)      DRY_RUN=1; shift ;;
    -y|--yes)       ASSUME_YES=1; shift ;;
    -h|--help)      usage; exit 0 ;;
    *)              die "unknown argument: $1 (try --help)" ;;
  esac
done

[[ ${#COMPONENTS[@]} -gt 0 ]] || COMPONENTS=(api web worker)

# Deduplicate while preserving order, so `deploy.sh api api` is harmless.
_deduped=()
for _c in "${COMPONENTS[@]}"; do
  case " ${_deduped[*]:-} " in *" $_c "*) continue ;; esac
  _deduped+=("$_c")
done
COMPONENTS=("${_deduped[@]}")

# ── Preflight ────────────────────────────────────────────────────────────

for bin in doctl jq git; do
  command -v "$bin" >/dev/null || die "$bin is not installed"
done
if [[ $BUILD -eq 1 ]]; then
  command -v docker >/dev/null || die "docker is not installed"
  docker info >/dev/null 2>&1 || die "the docker daemon is not running"
fi

doctl account get >/dev/null 2>&1 \
  || die "doctl is not authenticated (doctl auth init), or the current context lacks access"

APP_ID="${SVR_APP_ID:-}"
if [[ -z "$APP_ID" ]]; then
  APP_ID="$(doctl apps list --no-header --format ID,Spec.Name \
            | awk -v n="$APP_NAME" '$2 == n { print $1 }')"
  # A 404 or empty result here usually means the wrong doctl context, not
  # a missing app — doctl hides apps the token cannot see.
  [[ -n "$APP_ID" ]] || die "no app named '$APP_NAME' visible to this doctl context"
  [[ "$(wc -l <<<"$APP_ID")" -eq 1 ]] || die "more than one app named '$APP_NAME'"
fi

# ── Tag resolution ───────────────────────────────────────────────────────

if [[ -z "$TAG" ]]; then
  TAG="main-$(git rev-parse --short HEAD)"
  # A dirty tree makes the sha tag a lie: the image would contain code
  # that is in no commit, so a later rollback to this tag is unreproducible.
  if [[ -n "$(git status --porcelain)" ]] && [[ $BUILD -eq 1 ]]; then
    warn "working tree is dirty — image '$TAG' will not match commit $(git rev-parse --short HEAD)"
  fi
fi

# Repointing at a tag that was never pushed leaves the component pulling a
# nonexistent image, which App Platform reports only after the rollout
# fails. Cheaper to catch it here.
if [[ $BUILD -eq 0 ]]; then
  for c in "${COMPONENTS[@]}"; do
    # -o json, not `--format Tag --no-header`: list-tags ignores both of
    # those and prints its full table regardless, so a line-wise match
    # against it silently never succeeds.
    doctl registry repository list-tags "$c" -o json 2>/dev/null \
      | jq -e --arg t "$TAG" 'map(.tag) | index($t)' >/dev/null \
      || die "tag '$TAG' does not exist in DOCR repository '$c'"
  done
fi

# ── Plan ─────────────────────────────────────────────────────────────────

info "app        $APP_NAME ($APP_ID)"
info "components ${COMPONENTS[*]}"
info "tag        $TAG"
info "build      $([[ $BUILD -eq 1 ]] && echo 'yes (linux/amd64, push to DOCR)' || echo 'no (repoint only)')"

if [[ $DRY_RUN -eq 1 ]]; then
  info "dry run — nothing was built, pushed, or deployed"
  exit 0
fi

if [[ $ASSUME_YES -eq 0 ]]; then
  read -r -p "Proceed? [y/N] " reply
  [[ "$reply" =~ ^[Yy]$ ]] || { info "aborted"; exit 1; }
fi

# ── Build and push ───────────────────────────────────────────────────────
# App Platform runs linux/amd64. An unqualified build on Apple silicon
# produces arm64 images that fail to start, so --platform is mandatory.
# Emulation is cheap here because nothing compiles from source.

if [[ $BUILD -eq 1 ]]; then
  info "logging in to DOCR"
  doctl registry login >/dev/null

  for c in "${COMPONENTS[@]}"; do
    info "building $c ($TAG)"
    docker buildx build --platform linux/amd64 -f "$(dockerfile_for "$c")" \
      -t "$REGISTRY/$c:$TAG" -t "$REGISTRY/$c:latest" --load .

    info "pushing $c"
    docker push "$REGISTRY/$c:$TAG"
    # `latest` moves for convenience and for anyone running the image by
    # hand. The app spec never points at it — pinning the sha is what
    # makes a rollback "point at the previous tag" rather than "rebuild".
    docker push "$REGISTRY/$c:latest"
  done
fi

# ── Repoint the live spec ────────────────────────────────────────────────
# One update for all selected components, so two changed components mean
# one rollout instead of two sequential ones.

info "fetching live spec"
spec="$(doctl apps spec get "$APP_ID" --format json)"

# Sanity check before we send anything back: if the fetched spec has no
# secrets we would be about to strip them from a running app.
secret_count="$(jq '[(.services[]?,.workers[]?)|.envs[]?|select(.type=="SECRET")]|length' <<<"$spec")"
[[ "$secret_count" -gt 0 ]] || die "live spec came back with no SECRET envs — refusing to apply it"

for c in "${COMPONENTS[@]}"; do
  match="$(jq --arg repo "$c" \
    '[(.services[]?,.workers[]?)|select(.image.repository==$repo)]|length' <<<"$spec")"
  [[ "$match" -gt 0 ]] || die "no component in the live spec uses DOCR repository '$c'"

  spec="$(jq --arg repo "$c" --arg tag "$TAG" \
    '(.services, .workers) |= (map(if .image.repository == $repo then .image.tag = $tag else . end))' \
    <<<"$spec")"
done

info "current tags after patch:"
jq -r '(.services[]?,.workers[]?)|"    \(.name)  <-  \(.image.repository):\(.image.tag)"' <<<"$spec"

info "applying spec (this starts the rollout)"
# Branched rather than built as an array: macOS bash 3.2 treats the
# expansion of an empty array under `set -u` as an unbound variable.
if [[ $WAIT -eq 1 ]]; then
  doctl apps update "$APP_ID" --spec - --wait --format ID,DefaultIngress <<<"$spec"
else
  doctl apps update "$APP_ID" --spec - --format ID,DefaultIngress <<<"$spec"
fi

if [[ $WAIT -eq 1 ]]; then
  info "deployed ${COMPONENTS[*]} at $TAG"
  info "rollback: ./scripts/deploy.sh ${COMPONENTS[*]} --tag <previous-tag>"
else
  info "rollout started; watch it with: doctl apps list-deployments $APP_ID"
fi
