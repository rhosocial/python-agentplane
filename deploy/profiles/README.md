# Deployment profiles

Two ways to run the identity line beside the management console. Both reuse
`deploy/stack/docker-compose.yml`; a profile is an override file, not a second
stack.

| Profile | Control plane | Business data | Directory |
|---|---|---|---|
| `unified` | console + user app in the `user` database | tracker keeps its own `ghat` database | not projected; the console reads the identity database directly |
| `independent` | console + user app in `user` | business application keeps `ghat` | `directory-sync` projects the console's snapshot into `ghat` |

The unified profile is the small deployment: one operator, one database for
identity, and the tracker as a domain application. The independent profile is
for a business application that must not query the identity database: it reads
a projected directory instead, so the control plane can move or be locked down
without touching business code.

## Before starting

1. **Console hostname.** Set `CONSOLE_DOMAIN` and `USER_COOKIE_DOMAIN` in
   `deploy/stack/.env`. The console runs on its own host and reads the user
   app's session cookie, so the cookie must span the site
   (`USER_COOKIE_DOMAIN=.example.com`). An empty `USER_COOKIE_DOMAIN` keeps the
   base stack host-only, and the console then sees anonymous visitors.
2. **Keycloak.** The console needs three pieces the realm import does not
   create by itself (see `apps/console/README.md` for the exact calls):
   - an audience mapper for `console` on the `user_app` client, so its access
     token is accepted by the console;
   - the realm role `console-admin`, assigned to the operator;
   - optionally, a confidential `console-admin` service account with
     `manage-users`/`view-users`/`query-users`/`view-realm`/`query-groups` and
     the `kc-admin-api` client scope. Without it the accounts page is read-only
     and shows a notice.
3. **Directory token (independent only).** `CONSOLE_DIRECTORY_TOKEN` is a static
   bearer the projector sends. It is opt-in: with the variable empty the
   snapshot endpoint accepts only a JWT carrying `directory:read`.

## Start

```bash
# unified
docker compose -f deploy/stack/docker-compose.yml \
               -f deploy/profiles/unified/docker-compose.yml up -d --build

# independent (the unified override comes first)
docker compose -f deploy/stack/docker-compose.yml \
               -f deploy/profiles/unified/docker-compose.yml \
               -f deploy/profiles/independent/docker-compose.yml up -d --build
```

The console image builds from the checked-out sources: the compose override
passes `python-user`, `python-activerecord`, `python-activerecord-postgres` and
`agentplane-webui` as named build contexts.

## Verify

`verify-directory.sh` asks the console for a snapshot with the configured
token and reports its version and row counts:

```bash
CONSOLE_URL=https://console.example.com \
DIRECTORY_TOKEN=... \
./deploy/profiles/verify-directory.sh
```

For the independent profile, the projector's own cursor and rows live in the
business database:

```bash
docker compose -f deploy/stack/docker-compose.yml \
               -f deploy/profiles/independent/docker-compose.yml \
               exec postgres psql -U ghat -d ghat \
               -c 'select version from directory_state;' \
               -c 'select count(*) from app_users;'
```

A failed pull does not clear the projection: `directory-sync` logs the failure
and retries on its next interval, so business reads keep the last good
directory. That is the intended degraded mode; a *missing* projection
(`directory-init` never ran) is a deployment error and is logged as one.
