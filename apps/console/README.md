# agentplane console

The management console of an agentplane installation: applications, organisation,
access. It ships with the framework repository but is **not published**: a
deployment installs it from this directory.

- Web pages: dashboard, application catalogue, users, accounts, roles,
  permissions, groups, audit.
- The application catalogue is pulled from each application's
  `/.well-known/agent-app.json` and validated by `AppManifest`.
- Signing in is the user app's job; the console reads its session cookie and
  verifies the token locally against the issuer's JWKS (no request-path call).
- Organisation data is the shared identity database (`rhosocial-user` schema).
- A machine surface (`/api/v1`) returns the same data as typed models, guarded
  by the same scopes the pages use.

The pages load the shared `rhosocial-webui` stylesheets (`tokens.css`, then
`base.css`) from `/static/webui` before the console's own `console.css`; the
console sheet keeps only its components and reads the shared design tokens. Both
packages ship their files, so a page renders on an isolated network (no CDN).

Every page is one framework-neutral `pages.py` call; the FastAPI adapter only
translates. The same pages render from fixtures, so a change can be reviewed
without a database, Keycloak or an application:

```bash
agentplane-console pages render --out build/preview          # six languages
agentplane-console pages render --out build/preview --locale ar
```

```bash
uv pip install --python .venv3.15 -e apps/console
agentplane-console --host 127.0.0.1 --port 8090     # serve is the default
agentplane-console serve --ssl-certfile full.pem --ssl-keyfile key.pem
```

The command line is for serving, diagnosing and exporting; everyday user and
role changes belong on the pages or the REST surface:

| Command | What it does |
|---|---|
| `serve` | run the web application (the default) |
| `doctor` | report configuration, database, Keycloak and every application; exit 1 when a check fails |
| `db status` | print the row counts of the identity tables |
| `apps export [--out FILE]` | the application catalogue as JSON |
| `audit export [--out FILE] [--limit N]` | audit rows as JSON lines, newest first |
| `pages render --out DIR [--locale CODE]` | every page from fixtures |

REST (bearer token; the same token the browser session carries):

| Method and path | Permission |
|---|---|
| `GET /api/v1/users` ? `/roles` ? `/groups` ? `/permissions` | the matching `*.read` scope |
| `GET /api/v1/apps` | `console.apps:read` |
| `GET /api/v1/audit?limit=&action=&entity_type=` | `console.audit:read` |
| `PUT`/`DELETE /api/v1/users/{id}/roles/{role}` | `console.users:write` |
| `PUT`/`DELETE /api/v1/groups/{id}/members/{user}` | `console.groups:write` |

| Permission | Page or action |
|---|---|
| `console.apps:read` | dashboard, application catalogue |
| `console.users:read` / `:write` | users, accounts; role assignment, account enable/disable |
| `console.roles:read` | roles, permissions |
| `console.groups:read` / `:write` | groups; membership changes |
| `console.audit:read` | audit trail |
| `console.admin:admin` | everything (the realm role `console-admin` does the same) |

Configuration (`<BRAND>_CONSOLE_*`):

Every variable is composed from one bootstrap value, `APP_BRAND` (default
`RHOSOCIAL`), which the settings module reads once: a deployment running under
`APP_BRAND=ACME` reads `ACME_CONSOLE_ACCESS_COOKIE`, and no code is patched.
The names below are spelled under the default brand. The pre-brand form
(`CONSOLE_*`) is still read for one release as an alias — the branded name
wins, the old one is logged once — and disappears in the following release.

| Variable | Default | Meaning |
|---|---|---|
| `RHOSOCIAL_CONSOLE_ISSUER` | empty | Keycloak issuer; empty disables browser login |
| `RHOSOCIAL_CONSOLE_AUDIENCE` | `console` | the audience this console's tokens carry |
| `RHOSOCIAL_CONSOLE_LOGIN_URL` | empty | where an anonymous visitor signs in (user app `/auth/continue`) |
| `RHOSOCIAL_CONSOLE_ACCESS_COOKIE` | `RHOSOCIAL_ACCESS` | the access cookie the user app writes (alias: `CONSOLE_COOKIE`) |
| `RHOSOCIAL_CONSOLE_CSRF_COOKIE` | `csrf_token` | the double-submit cookie the user app writes and the console echoes |
| `RHOSOCIAL_CONSOLE_ADMIN_SCOPE` | `console.admin:admin` | a scope that marks an administrator |
| `RHOSOCIAL_CONSOLE_ADMIN_ROLE` | `console-admin` | a realm role that does the same |
| `RHOSOCIAL_CONSOLE_APPS` | empty | comma-separated base URLs of applications |
| `RHOSOCIAL_CONSOLE_CACHE_SECONDS` | `60` | how long a pulled manifest is reused (alias: `CONSOLE_APP_CACHE_SECONDS`) |
| `RHOSOCIAL_CONSOLE_KC_ADMIN_CLIENT_ID` | empty | the admin service account; empty disables account administration (alias: `CONSOLE_KEYCLOAK_CLIENT_ID`) |
| `RHOSOCIAL_CONSOLE_KC_ADMIN_CLIENT_SECRET` | empty | its secret (alias: `CONSOLE_KEYCLOAK_CLIENT_SECRET`) |
| `RHOSOCIAL_CONSOLE_KC_REALM` | from the issuer | the realm whose accounts are administered (alias: `CONSOLE_KEYCLOAK_REALM`) |
| `RHOSOCIAL_CONSOLE_KC_BASE_URL` | from the issuer | the Keycloak root (alias: `CONSOLE_KEYCLOAK_URL`) |
| `RHOSOCIAL_CONSOLE_AUDIT_FALLBACK` | empty | JSONL file for audit rows the database refuses |
| `RHOSOCIAL_CONSOLE_DIRECTORY_TOKEN` | empty | a static service token for the directory snapshot |
| `RHOSOCIAL_CONSOLE_MASTER_KEY` | empty | Fernet key(s) encrypting secrets in the settings table; the first encrypts, all decrypt (rotation) |
| `RHOSOCIAL_CONSOLE_CONFIG_FILE` | empty | a JSON or TOML settings document read between the environment and the table |
| `RHOSOCIAL_CONSOLE_LOCALE_MODE` | `auto` | `auto` negotiates the language, `fixed` serves one |
| `RHOSOCIAL_CONSOLE_LOCALE` | `en` | the language a `fixed` deployment serves |
| `RHOSOCIAL_CONSOLE_LOCALE_DEFAULT` | `en` | the fallback language in `auto` |
| `RHOSOCIAL_CONSOLE_LOCALES_EXTRA` | empty | comma-separated extra catalogue directories (a `locale.json` beside one names the language and may declare RTL) |
| `RHOSOCIAL_CONSOLE_HOST` / `_PORT` | `127.0.0.1` / `8090` | where the console listens |
| `RHOSOCIAL_CONSOLE_DB_*` | `RHOSOCIAL_USER_DB_*` | the shared identity database (the user app's names under the same brand, and then the built-in defaults) |

### System configuration table

Settings that change between deployments (and between restarts) live in the
`system_settings` table instead of the environment: `agentplane-console config`
reads and writes them. The table itself is created by the deployment from a
named query (see [Schema](#schema)); the console never issues DDL.

Sources are layered, later ones winning:

```
defaults  <  environment (bootstrap: database, bind address, TLS, master key)
          <  <BRAND>_CONSOLE_CONFIG_FILE (JSON or TOML, optional)
          <  system_settings (the operator's latest word)
```

Any layer can be omitted: with no file and no table rows the console is exactly
what the environment says, and a deployment that prefers a file over the table
just leaves the table empty. The framework ships the providers themselves
(`MappingSettings`, `FileSettings`, `LayeredSettings`, `SettingsProvider`); the
database-backed one is this console's (`ConfigStore`), and a deployment can add
its own without touching the pages.

| Command | What it does |
|---|---|
| `config list [--known] [--reveal] [--json]` | every stored setting (or every accepted key with its default) |
| `config get KEY [KEY …] [--reveal] [--json]` | one or more settings; exit 1 if any is unset |
| `config set KEY=VALUE [KEY=VALUE …]` | validate against `ConsoleSettings` and store (batch) |
| `config secret KEY=VALUE [KEY=VALUE …]` | the same, encrypted with `RHOSOCIAL_CONSOLE_MASTER_KEY` |
| `config unset KEY [KEY …]` | remove (a secret needs no key to be removed) |

Values are read as JSON when they parse as such (`port=8091`, `apps=["…"]`),
otherwise as strings; each is coerced to the setting's declared type and an
unknown key or a wrong type is refused before anything is written. Every write
is recorded in `audit_log` (`setting.set` / `setting.unset`), and a stored
secret is never printed unless `--reveal` is given.

Keys are the settings field names, so a field renamed with the branding rule
changes its key too: `cookie_name` is now `access_cookie` (environment
`<BRAND>_CONSOLE_ACCESS_COOKIE`), and a row stored under the old key is ignored
rather than applied.

Keys are the settings field names, so a field renamed with the branding rule
changes its key too: `cookie_name` is now `access_cookie` (environment
`<BRAND>_CONSOLE_ACCESS_COOKIE`), and a row stored under the old key is ignored
rather than applied.

The identity schema is the identity application's: `rar-user init` creates it,
and the console only reads it. Starting the console against an empty database
fails rather than creating a second copy of the tables.

### Schema

The console owns exactly one table, `system_settings`. Its DDL is a **named
query**: a plain `dialect`-first function returning a typed statement built on
that backend's own DDL, one module per backend under `models/impl/<vendor>/`.

| Module | Functions | Used by |
|---|---|---|
| `rhosocial.agentplane_console.models.impl.postgres.schema` | `system_settings`, `system_settings_drop` | the deployment |

PostgreSQL is the one implemented vendor; a second database is a sibling
package next to `impl/postgres`, never an edit of it.

A deploy applies the PostgreSQL module with the backend CLI:

```bash
python -m rhosocial.activerecord.backend.impl.postgres named-expression \
    rhosocial.agentplane_console.models.impl.postgres.schema.system_settings \
    --force --host <host> --database <db> --username <user>
```

Discovery and validation of the definitions need no database:

```bash
python -m rhosocial.activerecord.backend.impl.postgres named-expression \
    rhosocial.agentplane_console.models.impl.postgres --list
python -m rhosocial.activerecord.backend.impl.postgres named-expression \
    rhosocial.agentplane_console.models.impl.postgres.schema.system_settings --describe
```

> The `named-expression` command executes only `Executable` statements
> (DQL/DML). A typed `CreateTableStatement` carries no `statement_type`, so
> today `--dry-run` prints just its type name and execution refuses it. Until
> the backend CLI applies DDL, create the table from a migration context (a
> migration function calling
> `ctx.apply(resolve_named_expression(FQN, ctx.dialect))`) or apply the same
> definition programmatically, exactly as the tests do
> (`resolve_named_expression` plus `backend.execute` with
> `ExecutionOptions(stmt_type=StatementType.DDL)`).

The console itself never issues DDL: `agentplane-console db status` reports
what exists, and neither `serve` nor `config` creates a table. `AsyncSystemSetting`
in `models/system_settings.py` declares the row the console reads and writes; the
named query above is the one place the table is spelled. The steps a deployment
runs, in order, are declared in `models/impl/postgres/migration.py`, and
`agentplane-console db init` applies them behind the introspector guard.

### Database ownership

The console only owns its own table (`system_settings`), whose DDL lives in the
named queries above; the identity schema belongs to the user application. It
never creates, migrates or administers the database of a domain application:
each domain application brings its own database configuration and migrations.
When a deployment actually shares one database, applications keep their own
tables in their own schema or prefix them with the application namespace so
names cannot collide, and no application shares tables or joins across another
domain's tables.

Three pieces live in Keycloak, not here:

1. the user app's client needs an **audience mapper** for `console` (its access
   token is what this service verifies);
2. an administrator needs the realm role named by
   `RHOSOCIAL_CONSOLE_ADMIN_ROLE` (or a token carrying
   `RHOSOCIAL_CONSOLE_ADMIN_SCOPE`);
3. the console's service account needs `manage-users`, `view-users`,
   `query-users`, `view-realm` and `query-groups` from `realm-management`, **and
   the `kc-admin-api` client scope**. Keycloak 26.8 answers `401` on every admin
   call without that scope, even when the roles are present.
