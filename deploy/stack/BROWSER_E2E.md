# Browser end-to-end (human-assisted)

This is the one check that needs a real browser: Keycloak's login form, the
user-app session cookie, and the tracker's delegated confirmation page. The
automated suite covers each half with fakes; this checklist covers the seam.

Use one hostname for every service (for example `<local-host>`); cookies are
host-scoped, so the user-app and tracker-web must share it. Ports are a local
choice; the example below uses 8081–8086. Keep the real hostname and secrets in
the ignored `dev.env`, never in a tracked file.

## 0. Prepare

```bash
cd deploy/stack
# dev.env is gitignored; it carries the hostname, ports and generated secrets.
docker compose --env-file dev.env config --quiet
```

The local `dev.env` should set `PUBLIC_SCHEME=http`, `KC_PROXY_HEADERS=xforwarded`,
`REALM_FILE=./realm.dev.json`, `USER_SESSION_SECURE=false`, and the six loopback
ports. `realm.dev.json` is a **gitignored copy** of the tracked realm, patched to
the local host:

```bash
./init/patch-realm.py --domain http://<local-host>:8081 --file ./realm.dev.json
```

The `user_app` client must grant the tracker's audience. The realm carries one
audience mapper for `user` and one for `ghat`; without the `ghat` mapper the
tracker refuses the browser token even though the user-app accepted it.

## 1. Start the stack

Either let compose run its own PostgreSQL container:

```bash
docker compose --env-file dev.env up -d postgres keycloak
```

or, to use an **external** PostgreSQL server and run no database container at
all, export the database coordinates in the shell (the same values the
containers receive) and start only Keycloak:

```bash
export USER_DB_HOST=... USER_DB_PORT=5432 USER_DB_NAME=user \
       USER_DB_USER=... USER_DB_PASSWORD=... USER_DB_SSLMODE=require
export GHAT_DB_HOST=... GHAT_DB_PORT=5432 GHAT_DB_NAME=ghat \
       GHAT_DB_USER=... GHAT_DB_PASSWORD=... GHAT_DB_SSLMODE=require
docker compose --env-file dev.env up -d keycloak
```

Then initialise both schemas once:

```bash
docker compose --env-file dev.env run --rm --no-deps user-app \
    rar-user init --skip-existing
docker compose --env-file dev.env run --rm --no-deps tracker-rest \
    rhosocial-github-actions-tracker-db init
docker compose --env-file dev.env up -d user-app tracker-rest tracker-web tracker-mcp
```

`init/bootstrap.sh` does the same steps, but the explicit commands are easier to
read while debugging.

## 2. Human step: sign in once

Open `http://<local-host>:8081/` in a browser. Keycloak's login form is the only
place credentials are entered; complete it (and any required TOTP setup).

After the redirect, the page says **Signed in as …**. That proves:

- Keycloak issued a token,
- the user-app exchanged the code and set `RHOSOCIAL_SESSION`,
- the JIT created the local user and `external_identities` row.

## 3. The tracker's cookie (no manual handoff)

The tracker is a separate resource server; it cannot verify the user-app's HMAC
session. The user-app therefore also sets a second cookie:

| Cookie | Owner | Contents |
|---|---|---|
| `RHOSOCIAL_SESSION` | user-app | signed local session (`sub`, name, email, expiry) |
| `RHOSOCIAL_ACCESS` | tracker | Keycloak **access token** (JWT) |

Cookies are host-scoped, not port-scoped, so the browser that signed in to
`user-app` on `<local-host>:8081` sends `RHOSOCIAL_ACCESS` to `tracker-web` on
`<local-host>:8085` by itself. Redeeming a delegated link therefore needs **no
manual copy** — the same browser tab is already authenticated to both services.

The copy is only for the opt-in unit test: in the browser devtools →
Application → Cookies → `<local-host>:8081`, put the `RHOSOCIAL_ACCESS` value in
the gitignored file `tests/config/access_token.txt` (tracker worktree). Do not
paste it into a chat, an issue or a commit.

Verify the real token locally:

```bash
cd python-github-actions-tracker/.worktree/identity-integration
AP_KEYCLOAK_E2E=1 \
GHAT_OAUTH_ISSUER=http://<local-host>:8082/realms/rhosocial \
GHAT_OAUTH_AUDIENCE=ghat \
GHAT_E2E_SESSION_JWT="$(cat tests/config/access_token.txt)" \
.venv3.15/Scripts/python -m pytest tests/integration/test_keycloak_web_session.py -q
```

Expected: one passed test; the resolver names the same `sub` the user-app
showed.

## 4. Human step: redeem a delegated link

Use the MCP client against `http://<local-host>:8086/mcp` (or the tracker's MCP
endpoint through your agent). Call:

1. `request_repo_management` (or `delegated_request` with the `update_pat`
   purpose) with the bearer/agent identity.
2. The tool returns `uuid`, `url`, `expires_at`. Open `url` **in the same
   browser** (the `RHOSOCIAL_ACCESS` cookie is sent to tracker-web on the same
   host).
3. Complete the one-time form. The page is bound to the subject in the token;
   another user's cookie gets a refusal, not the form.
4. Call `delegated_wait` with the `uuid`. Expected: `status: completed`.
5. Call `list_repos` (for the repository purpose): the registration is visible.

The link is single-use: reopening it shows `410 Gone`, and a second `wait`
returns `redeemed`/no new action.

## What is covered automatically

- `tests/user_app/test_oidc.py` — PKCE and the authorization URL.
- `tests/user_app/test_web_session.py` — signed session, login/callback/logout.
- `tests/user_app/test_web_admin.py` — RBAC guards and CSRF writes.
- `tests/adapters/test_agentplane_delegated.py` — cookie → delegated page →
  redemption (fake resolver).
- `tests/integration/test_keycloak_web_session.py` — real Keycloak JWT in
  `RHOSOCIAL_ACCESS` (opt-in; this checklist supplies the token).
