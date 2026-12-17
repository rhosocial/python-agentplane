# agentplane console

The management console of an agentplane installation: applications, organisation,
access. It ships with the framework repository but is **not published**: a
deployment installs it from this directory.

- Web pages: dashboard, application catalogue, users, roles.
- The application catalogue is pulled from each application's
  `/.well-known/agent-app.json` and validated by `AppManifest`.
- Signing in is the user app's job; the console reads its session cookie and
  verifies the token locally against the issuer's JWKS (no request-path call).
- Organisation data is the shared identity database (`rhosocial-user` schema).

```bash
uv pip install --python .venv3.15 -e apps/console
agentplane-console --host 127.0.0.1 --port 8090
```

Configuration (`CONSOLE_*`):

| Variable | Default | Meaning |
|---|---|---|
| `CONSOLE_ISSUER` | empty | Keycloak issuer; empty disables browser login |
| `CONSOLE_AUDIENCE` | `console` | the audience this console's tokens carry |
| `CONSOLE_LOGIN_URL` | empty | where an anonymous visitor signs in (user app `/auth/continue`) |
| `CONSOLE_COOKIE` | `RHOSOCIAL_ACCESS` | the cookie the user app writes |
| `CONSOLE_ADMIN_SCOPE` | `console.admin:admin` | a scope that marks an administrator |
| `CONSOLE_ADMIN_ROLE` | `console-admin` | a realm role that does the same |
| `CONSOLE_APPS` | empty | comma-separated base URLs of applications |
| `CONSOLE_APP_CACHE_SECONDS` | `60` | how long a pulled manifest is reused |
| `CONSOLE_KEYCLOAK_CLIENT_ID` | empty | the admin service account; empty disables account administration |
| `CONSOLE_KEYCLOAK_CLIENT_SECRET` | empty | its secret |
| `CONSOLE_KEYCLOAK_REALM` | from the issuer | the realm whose accounts are administered |
| `CONSOLE_KEYCLOAK_URL` | from the issuer | the Keycloak root |
| `CONSOLE_AUDIT_FALLBACK` | empty | JSONL file for audit rows the database refuses |
| `CONSOLE_DB_*` | `USER_DB_*` | the shared identity database |

The identity schema is the identity application's: `rar-user init` creates it,
and the console only reads it. Starting the console against an empty database
fails rather than creating a second copy of the tables.

Three pieces live in Keycloak, not here:

1. the user app's client needs an **audience mapper** for `console` (its access
   token is what this service verifies);
2. an administrator needs the realm role named by `CONSOLE_ADMIN_ROLE` (or a
   token carrying `CONSOLE_ADMIN_SCOPE`);
3. the console's service account needs `manage-users`, `view-users`,
   `query-users`, `view-realm` and `query-groups` from `realm-management`, **and
   the `kc-admin-api` client scope**. Keycloak 26.8 answers `401` on every admin
   call without that scope, even when the roles are present.
