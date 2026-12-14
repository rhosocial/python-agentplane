#!/usr/bin/env bash
# deploy/stack/backup/backup.sh
#
# Dump every application database from the stack's PostgreSQL container into
# a timestamped directory, verify the archives, and prune directories older
# than BACKUP_RETENTION_DAYS.
#
#   ./backup/backup.sh
#
# Configuration comes from deploy/stack/.env (same file as the stack) or from
# the environment. Useful overrides:
#
#   BACKUP_DIR              where the timestamped directories go (default ./backups)
#   BACKUP_RETENTION_DAYS   days to keep (default 14)
#   BACKUP_DATABASES        space-separated list (default "keycloak user ghat")
#   POSTGRES_CONTAINER      container id/name; by default resolved through
#                           `docker compose ps -q postgres`
#
# The keycloak dump contains the realm signing keys. Losing it forces new keys
# and invalidates every issued token -- treat these archives as secrets.
set -euo pipefail

SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
STACK_DIR=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)
ENV_FILE=${ENV_FILE:-"$STACK_DIR/.env"}

if [ -f "$ENV_FILE" ]; then
    set -a
    # shellcheck disable=SC1090
    . "$ENV_FILE"
    set +a
fi

POSTGRES_USER=${POSTGRES_USER:-postgres}
BACKUP_DIR=${BACKUP_DIR:-"$STACK_DIR/backups"}
BACKUP_RETENTION_DAYS=${BACKUP_RETENTION_DAYS:-14}
BACKUP_DATABASES=${BACKUP_DATABASES:-"keycloak user ghat"}

# A relative BACKUP_DIR (the .env default is ./backups) is resolved against the
# stack directory, so the script works from any working directory.
if [ "${BACKUP_DIR#/}" = "$BACKUP_DIR" ]; then
    BACKUP_DIR="$STACK_DIR/${BACKUP_DIR#./}"
fi

log() { printf '[backup] %s\n' "$*"; }
die() { printf '[backup] error: %s\n' "$*" >&2; exit 1; }

command -v docker >/dev/null 2>&1 || die "docker is not on PATH"

if [ -z "${POSTGRES_CONTAINER:-}" ]; then
    [ -f "$ENV_FILE" ] || die "missing $ENV_FILE (or set POSTGRES_CONTAINER)"
    POSTGRES_CONTAINER=$(
        docker compose --project-directory "$STACK_DIR" --env-file "$ENV_FILE" \
            ps -q postgres | head -n 1
    )
fi
[ -n "$POSTGRES_CONTAINER" ] || die "postgres container not found -- is the stack running?"
docker inspect "$POSTGRES_CONTAINER" >/dev/null 2>&1 \
    || die "container '$POSTGRES_CONTAINER' does not exist"

STAMP=$(date -u +%Y%m%dT%H%M%SZ)
DEST="$BACKUP_DIR/$STAMP"
mkdir -p "$DEST"
chmod 700 "$BACKUP_DIR" "$DEST" 2>/dev/null || true

log "dumping into $DEST"
for database in $BACKUP_DATABASES; do
    archive="$DEST/$database.sql.gz"
    printf '[backup]   %-12s -> %s\n' "$database" "$(basename "$archive")"
    if ! docker exec -i "$POSTGRES_CONTAINER" \
        pg_dump --username "$POSTGRES_USER" --format=plain "$database" \
        | gzip -9 > "$archive"; then
        rm -f "$archive"
        die "dump of '$database' failed"
    fi
    gzip -t "$archive" || die "archive '$archive' is corrupt"
done

# Checksums make an incomplete copy detectable before a restore needs it.
(
    cd "$DEST"
    if command -v sha256sum >/dev/null 2>&1; then
        sha256sum ./*.sql.gz > SHA256SUMS
    else
        shasum -a 256 ./*.sql.gz > SHA256SUMS
    fi
)

log "pruning directories older than ${BACKUP_RETENTION_DAYS} days"
find "$BACKUP_DIR" -mindepth 1 -maxdepth 1 -type d \
    -mtime +"$BACKUP_RETENTION_DAYS" -print -exec rm -rf {} +

log "done: $DEST"
