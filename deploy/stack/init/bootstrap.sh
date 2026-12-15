#!/usr/bin/env bash
# deploy/stack/init/bootstrap.sh
#
# First-run helper for the identity stack. Idempotent -- safe to re-run.
#
#   1. checks that .env exists and docker compose is usable
#   2. starts PostgreSQL and waits for it
#   3. initialises the tracker schema once (idempotent deploy step)
#   4. starts Keycloak, the apps and Caddy
#   5. waits for Keycloak and prints the first-run instructions
#
# It deliberately does not create users, realms or secrets for you: those steps
# are documented in ../README.md and are meant to be done once, by a human.
set -euo pipefail

STACK_DIR=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
ENV_FILE="$STACK_DIR/.env"

log() { printf '[bootstrap] %s\n' "$*"; }
die() { printf '[bootstrap] error: %s\n' "$*" >&2; exit 1; }

[ -f "$ENV_FILE" ] || die "missing $ENV_FILE -- run: cp .env.example .env, then fill it in"
command -v docker >/dev/null 2>&1 || die "docker is not on PATH"
docker compose version >/dev/null 2>&1 || die "docker compose is not available"

COMPOSE=(docker compose --project-directory "$STACK_DIR" --env-file "$ENV_FILE")

# Read the same values compose will read, for messages only.
set -a
# shellcheck disable=SC1090
. "$ENV_FILE"
set +a

: "${AUTH_DOMAIN:?set AUTH_DOMAIN in .env}"
: "${APP_DOMAIN:?set APP_DOMAIN in .env}"
: "${API_DOMAIN:?set API_DOMAIN in .env}"

# wait_for_health <service> <seconds>
wait_for_health() {
    service=$1
    deadline=$(( $(date +%s) + $2 ))
    status=unknown
    while [ "$(date +%s)" -lt "$deadline" ]; do
        container=$("${COMPOSE[@]}" ps -q "$service" 2>/dev/null | head -n 1)
        if [ -n "$container" ]; then
            status=$(docker inspect --format \
                '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' \
                "$container" 2>/dev/null || echo unknown)
            [ "$status" = healthy ] && return 0
        fi
        sleep 2
    done
    return 1
}

log "starting PostgreSQL"
"${COMPOSE[@]}" up -d postgres
wait_for_health postgres 120 || die "PostgreSQL did not become healthy -- check: docker compose logs postgres"

log "initialising the tracker schema (idempotent)"
"${COMPOSE[@]}" run --rm --no-deps tracker-rest \
    rhosocial-github-actions-tracker-db init

SERVICES=(keycloak tracker-rest tracker-webhook tracker-web tracker-mcp caddy)
if docker image inspect "${USER_APP_IMAGE:-rhosocial/user-app:latest}" >/dev/null 2>&1; then
    log "initialising the user schema and RBAC preset (idempotent)"
    "${COMPOSE[@]}" run --rm --no-deps user-app rar-user init --skip-existing
    SERVICES+=(user-app)
else
    log "warning: ${USER_APP_IMAGE:-rhosocial/user-app:latest} is not available locally"
    log "         starting without user-app; pull/build it and run:"
    log "         docker compose up -d user-app"
fi

log "starting Keycloak, the apps and Caddy"
"${COMPOSE[@]}" up -d "${SERVICES[@]}"

log "waiting for Keycloak (realm import can take a couple of minutes)"
wait_for_health keycloak 300 || die "Keycloak did not become healthy -- check: docker compose logs keycloak"

cat <<EOF

[bootstrap] the stack is up.

  Issuer          https://${AUTH_DOMAIN}/realms/rhosocial
  Keycloak admin  https://${AUTH_DOMAIN}
  User app        https://${APP_DOMAIN}
  Tracker API     https://${API_DOMAIN}

First run, once:

  1. Sign in to the Keycloak Admin Console with the bootstrap admin from .env
     (username: ${KC_BOOTSTRAP_ADMIN_USERNAME:-bootstrap_admin}).
  2. In the master realm create a named admin user, assign the "admin" role,
     and then disable the bootstrap admin account.
  3. In the rhosocial realm assign that person the "service-admin" realm role.
  4. Configure realm SMTP (Realm settings -> Email) and export the realm back
     into deploy/keycloak/realm-rhosocial.json so a replay keeps it.
  5. Create the first end user and let the forced TOTP setup run.
  6. If APP_DOMAIN is not localhost:8000: run
     `APP_DOMAIN=<APP_DOMAIN> ./init/patch-realm.py`, then delete the realm in
     the console and restart Keycloak to replay the import (see README
     "Realm redirect URIs").

Keep AUTH_DOMAIN forever: it is baked into every issued token.
See deploy/stack/README.md for upgrades, backups and the incident runbook.

EOF
