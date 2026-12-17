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
                      ┌──────────┐   ┌──────────┐   ┌──────────────────┐
                      │ keycloak │   │ user-app │   │ tracker-rest     │
                      └────┬─────┘   └────┬─────┘   │ tracker-webhook  │
                           │              │         │ tracker-web      │
                           │              │         │ tracker-mcp      │
                           │              │         └────────┬─────────┘
                           └──────────────┼──────────────────┘
                                          ▼
                                   ┌────────────┐
                                   │ postgres   │  keycloak / user / ghat
                                   └────────────┘
```

Everything is one compose project (`rhosocial-identity`). In the full shape only
Caddy binds public ports; the other services are internal or bound to
`127.0.0.1`. A single-user deployment can omit Caddy entirely (see below).

> **Status.** `user-app` is the python-user application form (U1/U2). Its image
> is built from the `Dockerfile` in the python-user repository (see "The
> user-app image"). It now serves the REST shell plus the Keycloak login and
> session pages from `rhosocial.user_app.web`; management pages are landing
> incrementally. `init/bootstrap.sh` still starts without the image when it is
> absent, and says so. The environment-variable names it consumes are listed
> in `docker-compose.yml`.

## Files

| Path | Purpose |
|---|---|
| `docker-compose.yml` | the services, networks, volumes, healthchecks |
| `.env.example` | every knob; copy to `.env` (gitignored) and fill it in |
| `Caddyfile` | three hostnames, automatic HTTPS, commented local HTTP block |
| `init/postgres/01-create-databases.sh` | first boot: roles + `keycloak`, `user`, `ghat` |
| `init/patch-realm.py` | rewrite the realm's `user_app` URLs from `APP_DOMAIN` |
| `init/bootstrap.sh` | first run: start, wait for Keycloak, print next steps |
| `acceptance.sh` | post-deploy checks against a running stack |
| `backup/backup.sh` | timestamped `pg_dump` of all three databases, N-day retention |
| `backup/restore.md` | restore procedure, including a non-destructive rehearsal |

A deployment that also runs the management console adds an override from
`deploy/profiles/` (`unified`, or `independent` for a projected directory);
see `deploy/profiles/README.md` for the extra hostname and cookie setting.

## Prerequisites

- Docker Engine or Docker Desktop with Compose v2.
- `linux/amd64` or `linux/arm64/v8`: the tracker image is published as a
  multi-arch manifest, Keycloak / PostgreSQL / Caddy are multi-arch upstreams,
  and the user-app image builds natively on either (`python:3.15-slim`).
- Three DNS names (`APP_DOMAIN`, `AUTH_DOMAIN`, `API_DOMAIN`) resolving to this
  host, with inbound 80 and 443 reachable from the internet (Caddy needs them
  for ACME; 443/udp is optional, for HTTP/3).
- Roughly 2 GB of RAM and a persistent disk for the volumes.
- For the helper scripts: `bash` and `curl` (acceptance), Python 3 for
  `init/patch-realm.py`.

## Caddy is optional

Caddy exists for three things: public TLS with automatic renewal, the three
hostnames, and a public browser URL for the delegated confirmation pages. A
single-user deployment that runs on loopback (or behind its own tunnel) does
not need any of them:

```bash
# PostgreSQL + the two listeners a single user needs; no Caddy, no Keycloak,
# no user-app, no delegated links.
docker compose up -d postgres tracker-rest tracker-mcp
```

- The listeners bind `127.0.0.1`, so reach them from the same host or over an
  SSH tunnel. They are plain HTTP; nothing in the app requires TLS.
- Leave `GHAT_DELEGATED_WEB_URL` empty: the MCP listener then offers no
  delegated tools.
- Do not start `tracker-web`, `keycloak` or `user-app` in this shape. A static
  `GHAT_API_KEY` is the whole identity model.
- `init/bootstrap.sh` brings up Caddy; the manual `docker compose up` above is
  the no-proxy path.

The same rule holds inside the tracker repository: its own compose file has no
Caddy, and `rest` / `mcp` bind loopback by default.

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
docker compose run --rm --no-deps tracker-rest rhosocial-github-actions-tracker-db init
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

If `APP_DOMAIN` is not `localhost:8000`, patch the realm import file before
first start (see "Realm redirect URIs" below).

## Realm redirect URIs

`deploy/keycloak/realm-rhosocial.json` ships `http://localhost:8000/*` for the
`user_app` client (a neutral development default). Keycloak imports a realm only
when it does not exist, so a real deployment needs the import file patched
**and** the realm replayed:

```bash
cd deploy/stack
APP_DOMAIN=app.example.com ./init/patch-realm.py
# then: Keycloak console -> delete the rhosocial realm, and
docker compose restart keycloak
```

The script rewrites `rootUrl`, `redirectUris`, `webOrigins` and the
post-logout redirect of the `user_app` client. It is idempotent: the same
domain produces the same file, and a matching file is left untouched (so the
second run prints `unchanged`). A bare host gets `https://`; a local run passes
the scheme (`--domain http://<local-host>:8081`). `--file` edits
another copy and `--check` writes nothing and exits 1 when the file would change.

No real domain is committed -- the domain is deployment input, read from
`--domain` or `$APP_DOMAIN`.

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

### Local runs (no Caddy)

Use one hostname (for example `<local-host>`) and distinct ports; cookies are
host-scoped (port is not part of the cookie), so user-app on 8081 and
tracker-web on 8085 share the login cookie. No Caddy, no ACME, plain HTTP:

```bash
# in .env
APP_DOMAIN=<local-host>:8081
AUTH_DOMAIN=<local-host>:8082
API_DOMAIN=<local-host>:8083
PUBLIC_SCHEME=http
BIND_ADDR=0.0.0.0          # LAN access; 127.0.0.1 keeps it same-host only
KEYCLOAK_HTTP_PORT=8082
USER_APP_PORT=8081
TRACKER_REST_PORT=8083
TRACKER_WEBHOOK_PORT=8084
TRACKER_WEB_PORT=8085
TRACKER_MCP_PORT=8086
USER_SESSION_SECURE=false
TRACKER_DELEGATED_WEB_URL=http://<local-host>:8085
TRACKER_LOGIN_URL=http://<local-host>:8081/auth/continue
```

Set `KC_HOSTNAME=http://<local-host>:8082` for Keycloak and run
`./init/patch-realm.py --domain http://<local-host>:8081` (then
replay the realm, see "Realm redirect URIs"). The commented Caddy block below
is only needed if you want Caddy in front of the local ports.

The ports are a suggestion, not a contract: change them together in `.env` and
`TRACKER_DELEGATED_WEB_URL`. The only hard rule is that user-app and tracker-web
must stay on the same **host** so the session cookie is sent to both.

For the human-assisted browser flow (Keycloak login → `RHOSOCIAL_ACCESS` cookie
→ delegated page), see [`BROWSER_E2E.md`](BROWSER_E2E.md).

## Tracker listeners

The tracker runs four independently deployable listeners, all from one image
and one database:

| Service | Entrypoint | Container port | Host port | Public route |
|---|---|---|---|---|
| `tracker-rest` | `serve rest` | 8000 | `TRACKER_REST_PORT` | `API_DOMAIN` (everything else) |
| `tracker-webhook` | `serve webhook` | 18080 | `TRACKER_WEBHOOK_PORT` | `API_DOMAIN/webhooks/*` |
| `tracker-web` | `serve web` | 8002 | `TRACKER_WEB_PORT` | `APP_DOMAIN/auth/delegated*`, `/admin*` |
| `tracker-mcp` | `serve mcp` | 8001 | `TRACKER_MCP_PORT` | `API_DOMAIN/mcp*`, `/.well-known/oauth-protected-resource*` |

They share the `TRACKER_IMAGE` and the environment anchor in the compose file;
only the listener variables differ. `tracker-webhook` is the one process with
`GHAT_CAPTURE_WORKER_ENABLED=1` (the sole queue consumer). `tracker-mcp` gets
`GHAT_DELEGATED_WEB_URL` from `TRACKER_DELEGATED_WEB_URL` (set it to
`https://<APP_DOMAIN>` for full-stack; leave it empty when there is no web
listener, and no delegated tools appear). `tracker-web` reads the user-app's
`RHOSOCIAL_ACCESS` cookie (the Keycloak access token); the user-app's own
`RHOSOCIAL_SESSION` HMAC cookie is not verifiable here. `GHAT_LOGIN_URL` points
at the user-app's `/auth/continue`; an anonymous browser is sent there with a
`next` target, and the user-app refreshes the access token before returning.

Each listener owns its own database pool (`GHAT_POOL_MAX`, default 10). Size
the sum of the four against PostgreSQL's `max_connections`; a mixed
single-process shape (`serve all`) counts once.

`GHAT_RESOURCE_URL` is set to `https://<API_DOMAIN>/mcp`: it is the resource
identifier in the discovery metadata and the only basis for the SDK's
`Host`/`Origin` allowlist (without it only loopback `Host` headers pass and
Caddy requests get `421 Invalid Host header`). Caddy routes both `/mcp*` and
`/.well-known/oauth-protected-resource*` to this service, because OAuth
discovery starts from the metadata document under the same host.

**The tracker image must be built with the agentplane shell.** The MCP
entrypoint serves the tracker's agentplane-backed application, so the image
needs `rhosocial-agentplane` next to the tracker package. The tracker code on
this branch already imports it; the default tracker `Dockerfile` installs only
the tracker's declared dependencies, so add the sibling when building the
image (in development, from its local path: `pip install -e ../python-agentplane`,
or the matching worktree). python-user's image has the same requirement.

## The user-app image

`docker-compose.yml` references the image as `USER_APP_IMAGE`. Build it from
the `Dockerfile` in the python-user repository:

```bash
cd <python-user checkout>
docker build -t rhosocial/user-app:dev .
# in deploy/stack/.env: USER_APP_IMAGE=rhosocial/user-app:dev
```

The image installs `rhosocial-user[app]` and serves port 8000 with
`agentplane-admin --app rhosocial.user_app.serve:from_environment runserver`.
`from_environment` is the zero-argument factory `agentplane-admin` needs: it
reads the `USER_*` variables that `docker-compose.yml` sets (the database
selector, the static bearer, the public URL) and builds the application.

> **Development.** The `[app]` extra names `rhosocial-agentplane` by bare name
> and it is not on any package index. In a dev checkout install the local
> siblings from their paths first (from the python-user checkout:
> `pip install -e ../python-agentplane && pip install -e '.[app]'`), or bake
> them into a derived image; the Dockerfile documents that assumption. Only the
> deployment image pulls from an index.

## Acceptance

`acceptance.sh` checks a **running** stack in order and stops at the first
failure:

```bash
./acceptance.sh
ACCEPTANCE_TOKEN=<bearer> ./acceptance.sh     # also checks tools/list
```

It reads `.env` when present (or takes `ACCEPTANCE_APP_URL` /
`ACCEPTANCE_AUTH_URL` / `ACCEPTANCE_API_URL` / `ACCEPTANCE_MCP_URL` /
`ACCEPTANCE_ISSUER` / `ACCEPTANCE_TOKEN` overrides) and checks:

1. Keycloak discovery is reachable and names the issuer.
2. The tracker's `/.well-known/oauth-protected-resource/mcp` names the issuer.
3. `POST /mcp` without a token answers 401 with a `WWW-Authenticate: Bearer`
   challenge.
4. `https://<APP_DOMAIN>/` ends on Keycloak (the login redirect).
5. With `ACCEPTANCE_TOKEN`: `tools/list` succeeds and `delegated_request` is
   present.

It needs `bash` and `curl`. Checks 2, 3 and 5 describe an OAuth-mode MCP
deployment: a static bearer has no authorization server to advertise, so it
serves no metadata document, and the tracker's own early 401 has no challenge
before the SDK layers run. The default static-bearer stack fails those checks
by design; they pass once the tracker MCP is configured with
`GHAT_OAUTH_ISSUER` and a Keycloak-backed verifier.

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
5. Repeat for `tracker-rest`, `tracker-webhook`, `tracker-web` and `tracker-mcp`.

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
docker compose up -d --no-deps user-app tracker-rest tracker-webhook tracker-web tracker-mcp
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
docker compose up -d --no-deps tracker-rest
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
| `tracker-rest` is unhealthy, `readyz` fails | Schema not initialised or DB unreachable | `docker compose run --rm --no-deps tracker-rest rhosocial-github-actions-tracker-db init` |
| `502` from Caddy | Upstream not running/healthy | `docker compose ps`, `docker compose logs <service>` |
| `port is already allocated` | Another stack (for example `deploy/keycloak`) uses 8080/8000/18080 | Change the `*_PORT` values in `.env` |
| `tracker-mcp`: `421 Invalid Host header` | `GHAT_RESOURCE_URL` does not match the public MCP URL | Set it to `https://<API_DOMAIN>/mcp` and restart `tracker-mcp` |
| Tokens rejected only on one service | Clock skew | Keep host time in sync (`timedatectl`, w32time) |
