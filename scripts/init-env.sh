#!/usr/bin/env bash
# Write apps/api/.env and apps/worker/.env from their examples, with one
# generated SVR_INTERNAL_TOKEN in both. The worker refuses to start without
# it, and the API rejects it unless the two are byte-identical.
#
# An existing .env is never overwritten; if one of the two is already
# there, its token is reused so the pair still matches.
set -euo pipefail
cd "$(dirname "$0")/.."

api=apps/api/.env
worker=apps/worker/.env

token_in() {
  [[ -f "$1" ]] && sed -n 's/^SVR_INTERNAL_TOKEN=//p' "$1" | tail -n 1
}

token="$(token_in "$api" || true)"
[[ -n "$token" ]] || token="$(token_in "$worker" || true)"
[[ -n "$token" ]] || token="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"

for env in "$api" "$worker"; do
  if [[ -f "$env" ]]; then
    echo "kept     $env (already exists)"
    continue
  fi
  sed "s|^SVR_INTERNAL_TOKEN=.*|SVR_INTERNAL_TOKEN=${token}|" "$env.example" > "$env"
  echo "created  $env"
done

if [[ "$(token_in "$api")" != "$(token_in "$worker")" ]]; then
  echo "WARNING: SVR_INTERNAL_TOKEN differs between $api and $worker;" >&2
  echo "         the worker will be refused until they match." >&2
fi
