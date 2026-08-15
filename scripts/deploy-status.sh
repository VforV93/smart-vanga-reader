#!/usr/bin/env bash
#
# What is actually running right now, and did the last rollout land?
#
#     ./scripts/deploy-status.sh          # or: make deploy-status
#
# Read-only. Answers the three questions you have after a deploy: which
# image tag each component is on, whether the newest deployment reached
# ACTIVE, and whether the API is serving.
#
# The tag shown is the one in the LIVE spec, which is the truth — the
# committed .do/app.yaml drifts the moment anything is deployed from a
# different commit, so never read it for this.

set -euo pipefail

APP_NAME="${SVR_APP_NAME:-smart-vanga-reader}"

die() { printf '\033[31merror:\033[0m %s\n' "$*" >&2; exit 1; }
head2() { printf '\n\033[1m%s\033[0m\n' "$*"; }

for bin in doctl jq; do
  command -v "$bin" >/dev/null || die "$bin is not installed"
done

APP_ID="${SVR_APP_ID:-}"
if [[ -z "$APP_ID" ]]; then
  APP_ID="$(doctl apps list --no-header --format ID,Spec.Name \
            | awk -v n="$APP_NAME" '$2 == n { print $1 }')"
  [[ -n "$APP_ID" ]] || die "no app named '$APP_NAME' visible to this doctl context"
fi

INGRESS="$(doctl apps get "$APP_ID" --no-header --format DefaultIngress)"

head2 "App"
printf '  %-12s %s\n' "name" "$APP_NAME"
printf '  %-12s %s\n' "id" "$APP_ID"
printf '  %-12s %s\n' "url" "$INGRESS"

head2 "Running images (from the live spec)"
doctl apps spec get "$APP_ID" --format json \
  | jq -r '(.services[]?, .workers[]?)
           | "  \(.name | . + (" " * (12 - length)))  \(.image.repository):\(.image.tag)"'

head2 "Recent deployments"
doctl apps list-deployments "$APP_ID" -o json \
  | jq -r '.[:5][] | "  \(.phase | . + (" " * (10 - length)))  \(.created_at)  \(.cause)"'

head2 "Health"
# The API owns /healthz; a 200 here means the spec's routes, the image and
# the secrets are all good. Anything else and the deployment "succeeded"
# while the app is still broken.
code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 10 "$INGRESS/healthz" || echo "000")"
if [[ "$code" == "200" ]]; then
  printf '  \033[32m%s\033[0m  GET /healthz\n' "$code"
else
  printf '  \033[31m%s\033[0m  GET /healthz — see docs/deployment.md troubleshooting table\n' "$code"
fi
echo
