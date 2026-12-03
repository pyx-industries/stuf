#!/usr/bin/env bash
# Checks that the stack started with compose alone (`docker compose --profile
# zitadel up`, nothing exported in the shell) signs in: that the api and spa
# took zitadel-init's generated OIDC settings from
# .zitadel-bootstrap/generated.env when they started.
#
# Run it against a running stack, from the repository root; `make
# test-compose` starts one and runs this. It needs curl and python3.
#
#   - the api accepts a token from the local Zitadel, which it does only with
#     the generated OIDC_VALID_AUDIENCES (IDs, not application names) and
#     OIDC_ISSUER_HOST (without it Zitadel answers the discovery request with
#     a 404);
#   - the spa's config.js carries the generated OIDC_CLIENT_ID.
set -euo pipefail

API_URL="${API_URL:-http://localhost:${API_PORT:-8000}}"
SPA_URL="${SPA_URL:-http://localhost:${SPA_PORT:-3000}}"
ISSUER_URL="${ISSUER_URL:-http://localhost:8080}"
GENERATED_ENV="${GENERATED_ENV:-.zitadel-bootstrap/generated.env}"

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

# Prints one key's value from generated.env, without sourcing the file.
generated() {
  local value
  value="$(sed -n "s/^$1=//p" "$GENERATED_ENV" | tail -n 1)"
  [ -n "$value" ] || fail "$1 is missing from $GENERATED_ENV"
  printf '%s' "$value"
}

wait_for() {
  local i
  for i in $(seq 1 60); do
    if curl -fsS -o /dev/null "$1"; then
      return 0
    fi
    sleep 3
  done
  fail "$1 did not answer within 3 minutes"
}

[ -f "$GENERATED_ENV" ] || fail "$GENERATED_ENV not found: did zitadel-init run?"

wait_for "$API_URL/api/health"
wait_for "$SPA_URL/config.js"

client_id="$(generated ZITADEL_BACKUP_SERVICE_CLIENT_ID)"
client_secret="$(generated ZITADEL_BACKUP_SERVICE_CLIENT_SECRET)"
project_id="$(generated ZITADEL_STUF_PROJECT_ID)"
spa_client_id="$(generated OIDC_CLIENT_ID)"
if [ -n "${GITHUB_ACTIONS:-}" ]; then
  echo "::add-mask::$client_secret"
fi

# 1. Without a token the api refuses, so a 200 below means it checked one.
status="$(curl -s -o /dev/null -w '%{http_code}' "$API_URL/api/me")"
[ "$status" = 401 ] || fail "GET /api/me without a token gave $status, not 401"

# 2. A service account's token, from the local Zitadel.
token_endpoint="$(curl -fsS "$ISSUER_URL/.well-known/openid-configuration" |
  python3 -c 'import json, sys; print(json.load(sys.stdin)["token_endpoint"])')"
token="$(curl -fsS "$token_endpoint" \
  --data-urlencode grant_type=client_credentials \
  --data-urlencode "client_id=$client_id" \
  --data-urlencode "client_secret=$client_secret" \
  --data-urlencode "scope=openid urn:zitadel:iam:org:project:id:$project_id:aud" |
  python3 -c 'import json, sys; print(json.load(sys.stdin)["access_token"])')" ||
  fail "could not get a service account token from $token_endpoint"

# 3. The api accepts it.
response="$(curl -s -w '\n%{http_code}' -H "Authorization: Bearer $token" "$API_URL/api/me")"
status="${response##*$'\n'}"
[ "$status" = 200 ] ||
  fail "GET /api/me with a token from the local Zitadel gave $status: ${response%$'\n'*}"
echo "ok: the api accepts a token from the local Zitadel"

# 4. The spa signs in with the generated client ID.
curl -fsS "$SPA_URL/config.js" | grep -qF "oidcClientId: \"$spa_client_id\"" ||
  fail "the spa's config.js doesn't carry the generated OIDC_CLIENT_ID"
echo "ok: the spa's config.js carries the generated OIDC_CLIENT_ID"
