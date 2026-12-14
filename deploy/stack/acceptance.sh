#!/usr/bin/env bash
# deploy/stack/acceptance.sh
#
# Post-deploy acceptance for a RUNNING identity stack. It answers one question
# per check, in order, and stops at the first FAIL:
#
#   1. Keycloak discovery is reachable and names the expected issuer.
#   2. The tracker's RFC 9728 metadata document names that issuer.
#   3. The MCP endpoint refuses an anonymous request with 401 + a challenge.
#   4. The user-app login page redirects into Keycloak.
#   5. With ACCEPTANCE_TOKEN: tools/list works and delegated_request exists.
#
# Values come from deploy/stack/.env when it exists; every one can be
# overridden for a stack that is elsewhere:
#
#   APP_DOMAIN / AUTH_DOMAIN / API_DOMAIN   the three public hostnames
#   ACCEPTANCE_APP_URL                     default https://$APP_DOMAIN
#   ACCEPTANCE_AUTH_URL                    default https://$AUTH_DOMAIN
#   ACCEPTANCE_API_URL                     default https://$API_DOMAIN
#   ACCEPTANCE_MCP_URL                     default $ACCEPTANCE_API_URL/mcp
#   ACCEPTANCE_ISSUER                      default $AUTH_URL/realms/rhosocial
#   ACCEPTANCE_TOKEN                       bearer for check 5 (optional)
#
# Checks 2 and 5 need the tracker MCP to run in OAuth mode: a static bearer
# has no authorization server to advertise, so it serves no metadata document
# and exposes no delegated-link tools. The stack's default static-bearer mode
# therefore fails check 2 by design; see README "Acceptance".
#
# Requirements: bash, curl. Exit codes: 0 all checks passed, 1 first failure,
# 2 usage (missing domain or curl).

set -euo pipefail

STACK_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

if [ -f "$STACK_DIR/.env" ]; then
    set -a
    # shellcheck disable=SC1090
    . "$STACK_DIR/.env"
    set +a
fi

die() {
    printf 'FAIL %s\n' "$*" >&2
    exit "${2:-2}"
}

fail() {
    printf 'FAIL %s\n' "$*" >&2
    exit 1
}

ok() {
    printf 'OK   %s\n' "$*"
}

command -v curl >/dev/null 2>&1 || die "curl is not on PATH" 2

url_from() {
    # url_from <override> <domain> <name> -- https://<domain>, or the override
    override=$1
    domain=$2
    name=$3
    if [ -n "$override" ]; then
        printf '%s' "${override%/}"
        return
    fi
    [ -n "$domain" ] || die "set $name or its *_DOMAIN in .env"
    printf 'https://%s' "${domain%/}"
}

APP_URL=$(url_from "${ACCEPTANCE_APP_URL:-}" "${APP_DOMAIN:-}" ACCEPTANCE_APP_URL)
AUTH_URL=$(url_from "${ACCEPTANCE_AUTH_URL:-}" "${AUTH_DOMAIN:-}" ACCEPTANCE_AUTH_URL)
API_URL=$(url_from "${ACCEPTANCE_API_URL:-}" "${API_DOMAIN:-}" ACCEPTANCE_API_URL)
MCP_URL=${ACCEPTANCE_MCP_URL:-$API_URL/mcp}
ISSUER=${ACCEPTANCE_ISSUER:-$AUTH_URL/realms/rhosocial}
TOKEN=${ACCEPTANCE_TOKEN:-}

TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

CURL=(curl -sS --connect-timeout 10 --max-time 30)
HEADERS="$TMP/headers"
BODY=""

fetch() {
    # fetch <curl args...>: sets STATUS, BODY and HEADERS (last response).
    : >"$HEADERS"
    STATUS=$("${CURL[@]}" -o "$TMP/body" -D "$HEADERS" -w '%{http_code}' "$@" 2>"$TMP/curl.err") ||
        STATUS=000
    BODY=$(cat "$TMP/body" 2>/dev/null || true)
    if [ "$STATUS" = 000 ]; then
        fail "no answer from $* ($(tr -d '\r' <"$TMP/curl.err" | tail -n 1))"
    fi
}

header_value() {
    # header_value <name>: the last value of a response header.
    grep -i "^$1:" "$HEADERS" | tail -n 1 | sed 's/^[^:]*:[[:space:]]*//' | tr -d '\r' || true
}

mcp_post() {
    # mcp_post <json> [extra curl args...]
    payload=$1
    shift
    fetch "$MCP_URL" -X POST \
        -H 'Content-Type: application/json' \
        -H 'Accept: application/json, text/event-stream' \
        --data "$payload" "$@"
}

INITIALIZE='{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"acceptance","version":"0.0.0"}}}'

# --- 1. Keycloak discovery ---------------------------------------------------
fetch "$ISSUER/.well-known/openid-configuration"
[ "$STATUS" = 200 ] || fail "Keycloak discovery at $ISSUER answered $STATUS"
printf '%s' "$BODY" | grep -q '"issuer"' || fail "discovery document has no issuer field"
printf '%s' "$BODY" | grep -qF "$ISSUER" || fail "discovery does not name $ISSUER"
ok "Keycloak discovery reachable ($ISSUER)"

# --- 2. Protected resource metadata ------------------------------------------
PRM_URL="$API_URL/.well-known/oauth-protected-resource/mcp"
fetch "$PRM_URL"
if [ "$STATUS" = 404 ]; then
    fail "PRM at $PRM_URL is 404: this tracker MCP has no OAuth issuer (static bearer advertises nothing)"
fi
[ "$STATUS" = 200 ] || fail "PRM at $PRM_URL answered $STATUS"
printf '%s' "$BODY" | grep -qF "$ISSUER" || fail "PRM does not name the issuer $ISSUER"
ok "PRM names the issuer ($PRM_URL)"

# --- 3. Anonymous MCP request is challenged ----------------------------------
mcp_post "$INITIALIZE"
[ "$STATUS" = 401 ] || fail "anonymous MCP initialize answered $STATUS, expected 401"
CHALLENGE=$(header_value www-authenticate)
case "$CHALLENGE" in
    Bearer*) ;;
    *) fail "401 without a Bearer WWW-Authenticate challenge (got: ${CHALLENGE:-none})" ;;
esac
ok "MCP endpoint challenges anonymously (401, $CHALLENGE)"

# --- 4. User-app login redirects to Keycloak ---------------------------------
EFFECTIVE=$("${CURL[@]}" -L -o /dev/null -w '%{http_code} %{url_effective}' "$APP_URL/" 2>"$TMP/curl.err") ||
    fail "no answer from $APP_URL/ ($(tr -d '\r' <"$TMP/curl.err" | tail -n 1))"
APP_STATUS=${EFFECTIVE%% *}
APP_FINAL=${EFFECTIVE#* }
[ "$APP_STATUS" = 200 ] || fail "$APP_URL/ ended at $APP_FINAL with $APP_STATUS"
case "$APP_FINAL" in
    "$AUTH_URL"*) ;;
    *) fail "$APP_URL/ did not redirect to Keycloak (ended at $APP_FINAL)" ;;
esac
ok "user-app login redirects to Keycloak"

# --- 5. Authenticated MCP tools (optional) -----------------------------------
if [ -z "$TOKEN" ]; then
    printf 'SKIP authenticated tools/list (ACCEPTANCE_TOKEN is not set)\n'
else
    mcp_post "$INITIALIZE" -H "Authorization: Bearer $TOKEN"
    [ "$STATUS" = 200 ] || fail "authenticated initialize answered $STATUS"
    SESSION=$(header_value mcp-session-id)
    SESSION_ARGS=()
    if [ -n "$SESSION" ]; then
        SESSION_ARGS=(-H "Mcp-Session-Id: $SESSION")
    fi

    mcp_post '{"jsonrpc":"2.0","method":"notifications/initialized"}' \
        -H "Authorization: Bearer $TOKEN" "${SESSION_ARGS[@]+"${SESSION_ARGS[@]}"}" || true

    mcp_post '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' \
        -H "Authorization: Bearer $TOKEN" "${SESSION_ARGS[@]+"${SESSION_ARGS[@]}"}"
    [ "$STATUS" = 200 ] || fail "tools/list answered $STATUS"
    printf '%s' "$BODY" | grep -q '"tools"' || fail "tools/list returned no tools: $BODY"
    printf '%s' "$BODY" | grep -q '"delegated_request"' ||
        fail "delegated_request is not in the tool list"
    ok "tools/list succeeds and delegated_request is present"
fi

printf '\nall checks passed\n'
