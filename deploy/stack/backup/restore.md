# Restore procedure

`backup/backup.sh` writes one directory per run:

```
backups/20261215T101500Z/
├── ghat.sql.gz
├── keycloak.sql.gz
├── user.sql.gz
└── SHA256SUMS
```

Each archive is a plain-SQL `pg_dump` of one database, ownership and grants
included. There is no `CREATE DATABASE` in the dump: restore into an existing,
empty database owned by the matching role (`ghat`, `keycloak`, `user_app`).

> The `keycloak` archive contains the realm signing keys. Restoring an old copy
> rolls the keys back with it; restoring without it makes Keycloak generate new
> keys and all previously issued tokens become invalid. Treat backups as
> secrets.

All commands below run from `deploy/stack` with `.env` loaded:

```bash
cd deploy/stack
set -a; . ./.env; set +a
STAMP=20261215T101500Z          # the backup to restore
BACKUP=backups/$STAMP
```

## 1. Verify the archive before touching anything

```bash
(cd "$BACKUP" && sha256sum -c SHA256SUMS)   # macOS: shasum -a 256 -c SHA256SUMS
for db in keycloak user ghat; do gzip -t "$BACKUP/$db.sql.gz" && echo "$db ok"; done
```

## 2. Rehearse into a scratch database (non-destructive, always do this)

The rehearsal proves the archive is complete and readable before the real
database is dropped.

```bash
docker compose exec -T postgres dropdb --if-exists -U "$POSTGRES_USER" ghat_restore_check
docker compose exec -T postgres createdb -U "$POSTGRES_USER" ghat_restore_check

gunzip -c "$BACKUP/ghat.sql.gz" \
  | docker compose exec -T postgres psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d ghat_restore_check

# Compare with the live database: both queries must return the same number.
docker compose exec -T postgres psql -U "$POSTGRES_USER" -d ghat_restore_check \
  -c "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public';"
docker compose exec -T postgres psql -U "$POSTGRES_USER" -d ghat \
  -c "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public';"

docker compose exec -T postgres dropdb -U "$POSTGRES_USER" ghat_restore_check
```

Repeat for `keycloak` (its `realm` table is a good marker) and `user`
(`information_schema` or the migration table).

## 3. Take a safety dump of the current state

Even a broken database is better than none. Never restore without this.

```bash
./backup/backup.sh
# note the new directory printed at the end; it is the rollback point
```

## 4. Stop the writers

```bash
docker compose stop caddy user-app tracker keycloak
```

PostgreSQL stays up. Nothing is writing to the three databases now.

## 5. Restore one database at a time

```bash
restore_database() {
    db=$1          # keycloak | user | ghat
    owner=$2       # keycloak | user_app | ghat
    docker compose exec -T postgres psql -U "$POSTGRES_USER" -d postgres -c \
      "SELECT pg_terminate_backend(pid) FROM pg_stat_activity
        WHERE datname = '$db' AND pid <> pg_backend_pid();"
    docker compose exec -T postgres dropdb -U "$POSTGRES_USER" --if-exists "$db"
    docker compose exec -T postgres createdb -U "$POSTGRES_USER" -O "$owner" "$db"
    gunzip -c "$BACKUP/$db.sql.gz" \
      | docker compose exec -T postgres psql -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$db"
}

restore_database keycloak keycloak
restore_database user user_app
restore_database ghat ghat
```

`ON_ERROR_STOP=1` matters: without it psql keeps going after a failed
statement and leaves a half-restored database that looks fine.

If a restore fails halfway, stop and drop/recreate that database again before
retrying -- do not restore on top of a partial load.

## 6. Start and verify

```bash
docker compose up -d
docker compose ps

# Keycloak answers with the same issuer as before the restore.
curl -fsS "https://$AUTH_DOMAIN/realms/rhosocial/.well-known/openid-configuration" \
  | python -c "import json,sys; print(json.load(sys.stdin)['issuer'])"

# The tracker's readiness probe asks its database for one round trip.
curl -fsS "https://$API_DOMAIN/readyz"

# Log in through the browser once; TOTP and the existing realm users must work.
```

## 7. Rollback

If verification fails, restore the safety dump from step 3 with the same
procedure, or restore the whole PostgreSQL volume from a filesystem snapshot.
Do not attempt to "fix" a partially restored Keycloak database by hand.

## Restoring onto a fresh volume

A brand new `pgdata` volume runs `init/postgres/01-create-databases.sh` on its
first boot, which recreates the roles and empty databases from the current
`.env` passwords. Then restore the three archives as in step 5. If the old
`.env` passwords are unknown, set new ones -- the roles are recreated with
them, and the dumps do not carry role passwords.
