# Identity stack (single tenant)

Configuration-as-code for one deployment of the identity line: a shared
PostgreSQL, Keycloak as the OIDC issuer, the python-user application, the
GitHub Actions tracker, and Caddy for TLS.

```
                    ┌─────────────────────────────────────────────┐
  Internet ──80/443─►│ caddy  (automatic ACME, only public ports)   │
                    └───────┬──────────────┬──────────────┬───────┘
                            │              │              │
                AUTH_DOMAIN │   APP_DOMAIN │  API_DOMAIN  │
                            ▼              ▼              ▼
                      ┌──────────┐   ┌──────────┐   ┌──────────┐
                      │ keycloak │   │ user-app │   │ tracker  │
                      └────┬─────┘   └────┬─────┘   └────┬─────┘
                           └──────────────┼──────────────┘
                                          ▼
                                   ┌────────────┐
                                   │ postgres   │  keycloak / user / ghat
                                   └────────────┘
```

Everything is one compose project (`rhosocial-identity`). Only Caddy binds
public ports; the other services are internal or bound to `127.0.0.1`.

> **Status.** `user-app` is the python-user application form (U1/U2). Until its
> image is published, that service is the deployment contract rather than a
> runnable image -- the rest of the stack starts without it
> (`init/bootstrap.sh` detects this and says so). The environment-variable
> names it consumes are listed in `docker-compose.yml`; when U1/U2 lands with
> different names, only that mapping changes.

## Files

| Path | Purpose |
|---|---|
| `docker-compose.yml` | the five services, networks, volumes, healthchecks |
| `.env.example` | every knob; copy to `.env` (gitignored) and fill it in |
| `Caddyfile` | three hostnames, automatic HTTPS, commented local HTTP block |
| `init/postgres/01-create-databases.sh` | first boot: roles + `keycloak`, `user`, `ghat` |
| `init/bootstrap.sh` | first run: start, wait for Keycloak, print next steps |
| `backup/backup.sh` | timestamped `pg_dump` of all three databases, N-day retention |
| `backup/restore.md` | restore procedure, including a non-destructive rehearsal |

## Prerequisites

- Docker Engine or Docker Desktop with Compose v2.
- Three DNS names (`APP_DOMAIN`, `AUTH_DOMAIN`, `API_DOMAIN`) resolving to this
  host, with inbound 80 and 443 reachable from the internet (Caddy needs them
  for ACME; 443/udp is optional, for HTTP/3).
- Roughly 2 GB of RAM and a persistent disk for the volumes.

## Install

### 1. Fill in `.env`

```bash
cd deploy/stack
cp .env.example .env
```

Set the three domains, the ACME email and every `change-me` password. Generate
passwords with `openssl rand -base64 24` or similar. `.env` is gitignored; never
commit it.

### 2. Validate the rendered configuration

```bash
docker compose -f docker-compose.yml --env-file .env config
```

This is also the check to run after editing the compose file: it catches
unset required variables and YAML errors without starting anything.

### 3. First start

```bash
./init/bootstrap.sh
```

It starts PostgreSQL (the init script creates the three databases and their
roles on the empty volume), initialises the tracker schema once, starts the
remaining services, waits for Keycloak's realm import, and prints the URLs.

Manual equivalent:

```bash
docker compose up -d postgres
docker compose run --rm --no-deps tracker rhosocial-github-actions-tracker-db init
docker compose up -d
```

### 4. First admin

The bootstrap admin from `.env` exists only on the first Keycloak start; it is
stored in the database afterwards.

1. Open `https://<AUTH_DOMAIN>` and sign in with
   `KC_BOOTSTRAP_ADMIN_USERNAME` / `KC_BOOTSTRAP_ADMIN_PASSWORD`.
2. In the **master** realm create a named admin user and assign the `admin`
   role. Then disable the bootstrap admin.
3. In the **rhosocial** realm assign that person the `service-admin` realm role
   (the app-level admin role; it is not a Keycloak admin role).
4. Configure realm SMTP under **Realm settings → Email**, then export the realm
   back into `deploy/keycloak/realm-rhosocial.json` so a replay keeps it.
5. Create the first end user and complete the forced TOTP registration.

If `APP_DOMAIN` is not `localhost:8000`, update the `user_app` redirect URIs in
`deploy/keycloak/realm-rhosocial.json` first, then delete the realm and restart
Keycloak (import happens only at startup; an existing realm is skipped).

## Domain and certificate model

### The issuer is immutable

Keycloak publishes:

```
https://<AUTH_DOMAIN>/realms/rhosocial
```

as the `iss` claim of every token. Resource servers compare it, JWKS is fetched
under it, and clients cache it. **Treat `AUTH_DOMAIN` as permanent**, like a
database name.

If it must change, it is a migration, not a rename:

1. Point the new name at the same Keycloak and add it to `KC_HOSTNAME` /
   keep the old name serving.
2. Teach every resource server to accept both issuers during the transition.
3. Re-issue tokens, wait out their lifetime (access tokens 300 s, refresh
   tokens longer), then remove the old issuer and the old DNS name.

Renaming without this leaves every existing token unverifiable and every
client pointed at a dead issuer.

### Per-host certificates, not wildcard

By default Caddy obtains one certificate per hostname (three names, three
certificates) using HTTP-01 or TLS-ALPN-01. That is the whole configuration:
no certificate files, no renewal cron.

A wildcard certificate needs the DNS-01 challenge and a DNS provider plugin,
which the stock `caddy:2.11-alpine` image does not contain. If you need
`*.example.com`, rebuild Caddy with the provider module (`xcaddy`) and switch
the site addresses to the wildcard with a `tls { dns <provider> ... }` block.
Per-host names are simpler and are the recommended default.

### ACME

- Caddy stores certificates and the ACME account in the `caddy_data` volume.
  Keep it: deleting it means re-issuing (and hitting Let's Encrypt rate limits).
- `ACME_EMAIL` receives expiry notices.
- While testing DNS or firewall changes, uncomment the staging `acme_ca` line
  in `Caddyfile` to avoid production rate limits.
- Behind a CDN or with port 80 blocked, HTTP-01 fails; TLS-ALPN-01 only needs
  443, and DNS-01 is required if 443 is also blocked.

### Local runs

Use the commented `http://localhost:808{1,2,3}` block at the bottom of
`Caddyfile` (app, Keycloak, tracker on separate ports) and comment out the
three public site blocks. No DNS, no ACME, no certificate warnings. For a full
browser login also add an override file setting
`services.keycloak.environment.KC_HOSTNAME: http://localhost:8082` and point the
realm's `user_app` redirect URIs at `http://localhost:8081`; the production
issuer in `.env` stays untouched.

## Upgrade

### Applications: rolling restart, no maintenance window

The app containers are stateless (state is in PostgreSQL), so they can be
replaced while the stack serves:

1. Run schema migrations **once**, as a deploy step, before rolling:
   `docker compose run --rm --no-deps user-app <migrate command>` (or let the
   app's startup migration run while only one replica exists). Migrations must
   be expand/contract -- the old code still runs against the new schema during
   the roll.
2. Start a second replica with the new image while the old one keeps serving:
   `docker compose up -d --no-deps --no-recreate --scale user-app=2 user-app`.
3. Wait for both containers to report `healthy` (`docker compose ps`).
4. Remove the old container (`docker rm -f <old-id>`), leaving the new one. Caddy
   load-balances across the replicas by service name, so no request hits a
   stopped upstream.
5. Repeat for `tracker`.

`docker compose up -d --no-deps user-app` on a single replica also works but is
a brief 502, not zero downtime. If you need a guaranteed no-blip deploy, run the
stack under an orchestrator with rolling-update semantics instead.

### Keycloak: maintenance window

Keycloak is the one component that cannot be rolled casually. Upgrades may
migrate its Liquibase schema irreversibly, and all logins fail while it
restarts.

1. Announce the window; stop `caddy` (or leave it and accept 502 on auth).
2. Back up: `./backup/backup.sh` -- at minimum `keycloak.sql.gz`.
3. Note the current image tag; you cannot downgrade the database.
4. Bump `quay.io/keycloak/keycloak` in `docker-compose.yml`, then:
   `docker compose pull keycloak && docker compose up -d --no-deps keycloak`.
5. Wait for `healthy`, verify the issuer and a test login, then start Caddy.
6. Patch releases can be done in-place; treat every minor/major as a window.

Existing sessions survive a restart (they are in the database), but clients see
errors while the container is down.

### PostgreSQL

Minor upgrades are in-place. A major version needs a dump/restore (or
`pg_upgrade`) into a new volume; use `backup/backup.sh` first and follow
`backup/restore.md` onto the new instance. PostgreSQL 18 keeps `PGDATA` under
`/var/lib/postgresql/18/docker`, which is why the volume mounts the parent.

## Backup and restore

```bash
./backup/backup.sh                 # all three databases, timestamped + checksums
BACKUP_RETENTION_DAYS=30 ./backup/backup.sh
```

Cron example (daily 03:15, logs kept):

```
15 3 * * * cd /srv/rhosocial/deploy/stack && ./backup/backup.sh >> /var/log/rhosocial-backup.log 2>&1
```

The archives are plain SQL, compressed; ownership and grants are included, so
restore into a database owned by the matching role. `backup/restore.md` has the
full procedure, including a non-destructive rehearsal into a scratch database
and the rollback path.

What is not in the backup: `.env` (store it in your secret manager), the Caddy
certificates (re-issuable) and the Docker volumes themselves.

## Incident runbook

### A token or session leaked

1. Revoke in Keycloak: **Users → (user) → Sessions → Sign out all**, or
   **Sessions** for a single session. For refresh/offline tokens delete the
   offline sessions under **Clients → (client) → Offline access**.
2. If the token came from a dev static bearer, rotate it instead (below).
3. Check **Realm settings → Events** (enable event logging if off) for the
   client and IP that used it.

### A static bearer or API key leaked

```bash
# edit .env: AGENTPLANE_STATIC_BEARER and/or GHAT_API_KEY
docker compose up -d --no-deps user-app tracker
```

An empty value disables the key; a new random value invalidates the old one.

### A client secret leaked

Regenerate the secret in **Clients → (client) → Credentials**, update the app's
`.env`, restart that app.

### The realm signing key may be compromised

1. **Realm settings → Keys**: add a new key (RSA, active) so Keycloak signs
   with it while the old public key is still published.
2. Wait for every resource server's JWKS cache TTL (the framework clamps it)
   plus the access-token lifetime.
3. Remove the old key, then sign out all sessions.

### Database credentials leaked

```bash
docker compose exec postgres psql -U postgres -c "ALTER ROLE ghat PASSWORD 'new';"
# update GHAT_DB_PASSWORD in .env, then:
docker compose up -d --no-deps tracker
```

Repeat per role. Note that changing `.env` alone does nothing: the init script
only runs on an empty volume.

### Keycloak is down

Existing access tokens keep verifying while a resource server still has a
JWKS cache (and Keycloak is not in the request path by design), but new logins
and refreshes fail. Restore service first; do not rotate anything during the
outage.

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| `401 invalid_issuer` / all tokens rejected | `AUTH_DOMAIN` differs from the issuer the app expects, or Keycloak started with the wrong `KC_HOSTNAME` | Check `https://<AUTH_DOMAIN>/realms/rhosocial/.well-known/openid-configuration`; align `.env`, restart Keycloak |
| Caddy: `no certificate available`, ACME errors | DNS not pointing here, 80/443 blocked, `.example.com` domains, rate limit | `dig` the names, open the ports, use real FQDNs, switch to the staging CA while testing |
| Keycloak did not import the realm | Realm already exists (import is skipped) or JSON invalid | `docker compose logs keycloak`; delete the realm in the console, restart; validate JSON |
| `password authentication failed` after editing `.env` | Init scripts only run on an empty volume | `ALTER ROLE ... PASSWORD` in psql, or recreate the volume and restore |
| Keycloak redirects to `localhost` or an internal name | `KC_HOSTNAME` not the public URL | Fix `AUTH_DOMAIN`, restart |
| `user-app` exits immediately | `USER_APP_IMAGE` missing or wrong | `docker image inspect`, pull/build the image; the rest of the stack runs without it |
| `tracker` is unhealthy, `readyz` fails | Schema not initialised or DB unreachable | `docker compose run --rm --no-deps tracker rhosocial-github-actions-tracker-db init` |
| `502` from Caddy | Upstream not running/healthy | `docker compose ps`, `docker compose logs <service>` |
| `port is already allocated` | Another stack (for example `deploy/keycloak`) uses 8080/8000/18080 | Change the `*_PORT` values in `.env` |
| Tokens rejected only on one service | Clock skew | Keep host time in sync (`timedatectl`, w32time) |
