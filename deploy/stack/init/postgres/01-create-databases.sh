#!/bin/sh
# deploy/stack/init/postgres/01-create-databases.sh
#
# Runs once from the PostgreSQL image entrypoint, when the data directory is
# empty. Creates one login role and one database per service so no two
# services share a database account:
#
#   keycloak -> database keycloak (Keycloak's own schema)
#   user_app -> database user     (python-user)
#   ghat     -> database ghat     (github-actions-tracker)
#
# The script is re-runnable by hand: roles are created if absent and their
# password is re-applied; databases are created if absent. "user" is a SQL
# keyword, so every identifier goes through psql's %I quoting.
set -eu

: "${POSTGRES_USER:?the postgres entrypoint sets this}"
: "${KEYCLOAK_DB_PASSWORD:?set KEYCLOAK_DB_PASSWORD in .env}"
: "${USER_DB_PASSWORD:?set USER_DB_PASSWORD in .env}"
: "${GHAT_DB_PASSWORD:?set GHAT_DB_PASSWORD in .env}"

psql_admin() {
    psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres "$@"
}

ensure_role() {
    role=$1
    password=$2
    psql_admin --set=role="$role" --set=password="$password" <<'SQL'
SELECT format('CREATE ROLE %I LOGIN PASSWORD %L', :'role', :'password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'role') \gexec
SELECT format('ALTER ROLE %I WITH LOGIN PASSWORD %L', :'role', :'password') \gexec
SQL
}

ensure_database() {
    database=$1
    owner=$2
    psql_admin --set=database="$database" --set=owner="$owner" <<'SQL'
SELECT format(
           'CREATE DATABASE %I OWNER %I ENCODING %L TEMPLATE template0',
           :'database', :'owner', 'UTF8'
       )
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = :'database') \gexec
SQL
}

ensure_role keycloak "$KEYCLOAK_DB_PASSWORD"
ensure_role user_app "$USER_DB_PASSWORD"
ensure_role ghat "$GHAT_DB_PASSWORD"

ensure_database keycloak keycloak
ensure_database user user_app
ensure_database ghat ghat

echo "deploy/stack: databases keycloak, user, ghat are ready"
