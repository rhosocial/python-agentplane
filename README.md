# rhosocial-agentplane

The framework of the [Agent Data Plane](https://github.com/rhosocial) family.
It turns **Service-MVC-App**-compliant services into Agent Data Plane members:
one library providing the unified **MCP / REST / Web / CLI** shells, the app
assembly root (Container), pluggable extension points (storage / provider /
frontend modules), and the guard tests that enforce the pattern's hard rules.

Concept chain of the family:

```
Service-MVC-App (pattern: how to write)      ← this repo carries the spec
        ↓ provided by
python-agentplane (framework: what you get)  ← this repo
        ↓ powers the projects
Agent Data Plane (the family of services)    ← e.g. python-github-actions-tracker,
                                               python-email-tracker
```

## Status

**A0.1–A0.5 and A1.1 have landed on `feature/c-layer`.** The K0 baseline
(`deploy/keycloak/`, local Keycloak Docker deployment, config as code) is in
place, and the framework core, the REST/CLI/MCP shells, the guard primitives,
the composition root and `agentplane-admin` now exist. The framework API is
*harvested* from real instances rather than designed in the abstract: the basis
is the **verified surface of `python-github-actions-tracker` plus API-freeze
discipline**, not the previously planned "wait for email-tracker P2" trigger.
`python-email-tracker` is paused and will contribute only v0.x increments if it
resumes.

Work order (identity line first, per vistart's 2026-11-06 decision):

- [x] **K0** — Keycloak baseline (compose + realm skeleton; verified 2026-11-06,
      see `deploy/keycloak/README.md`)
- [ ] **A0/A1** — agentplane v0 core (ActionSpec, paired Action/Controller/
      Surface/Application, View, security core, guard primitives, Container and
      `agentplane-admin`) ← *A0.1–A0.5, A1.1 and A1.2 landed on `feature/c-layer`*
- [ ] **A1.3** — tracker migration onto the framework (the acceptance test)
- [ ] **U1/U2** — python-user application shape (REST+CLI → Web; app-side plans
      live in the python-user repo)
- [ ] **A2** — provisioning and Keycloak rollout (the MCP shell and
      `AsyncKeycloakResolver` already landed in A1.1)
- [ ] mcpserver deprecated after an observation period

See `AGENTS.md` and the local working plans.

**Scope boundary:** this framework delivers the Service / Controller / View / App
skeleton of the pattern, the four Shell contracts, the security core, module
protocols and guard tests. The pattern-level **M layer** is provided by
`python-activerecord`; each Service may also own a *private* M (its own tables,
Redis keys, object storage) that the Controller never sees or interacts with.
Whether those backends share the pattern-level database or use separate pools is
an App configuration decision; the framework supplies named backends and
injection, not a fixed topology. A **Controller groups Actions**, and an Action
is a standalone `Action` / `AsyncAction` object (`run(ctx) -> V`) declared by an
`ActionSpec` — there is no `action_` naming convention. Cross-cutting concerns
(access, logging, audit, tracing) are `Surface` Features with `wrap` for
admission and `observe` for outcome; they are attached at mount time, not on the
Controller, and the same path handles user Bearer tokens and webhook HMAC. Sync
and async tracks are peers that never import or bridge into each other: Flask /
sync CLI mount a sync `Application`, FastAPI / MCP SDK / async CLI mount an
async `AsyncApplication`. HTTP servers / routing are left to FastAPI, Flask, etc.
(with uvicorn or gunicorn); request validation is optional via the protocol-neutral
`Input` contract, with a `[pydantic]` extra as the default implementation. Application
topology — one app or many —
is the developer's choice; the framework only supplies registration primitives.
See "框架边界" in `AGENTS.md` for the full do / don't rationale.

`python-agentplane` will also absorb `python-mcpserver` (JWT/JWKS verification,
scope enforcement promoted to shared framework-core concerns for all four
ends) after its last 1.0-line release. The platform's OAuth 2.1 issuer is
**Keycloak** (local Docker deployment) — the self-hosted `python-authserver`
project was sealed on 2026-11-06 in favor of it.

### Delegated confirmation pages confirm in place

A delegated action link is redeemable once, and the redemption happens in the
submission. The page therefore answers the submission instead of navigating to
it: the form is submitted with `fetch`, the button is disabled while the
request is in flight, and the outcome appears under the form. Reloading or
going back can no longer reopen a consumed URL and report "this link has
expired" for an operation that succeeded.

`POST /auth/delegated/{token}` (and `/execute`, and `GET .../result`) answers
JSON when the request carries `Accept: application/json` or
`X-Requested-With: XMLHttpRequest`, and HTML otherwise (the no-JS fallback).
Both tracks and both adapters share one contract —
`shell/web/delegated_json.py`: `state`, `decision`, `error_code`,
`error_message`, `purpose`, `redirect` (step-up only), `csrf_token` (only when
rotated), `note`, plus `result` when an execution produced one. A resubmission
reports the state the link reached rather than a 410; a payload result is still
handed out exactly once. The only navigation the page performs is the step-up
URL the server asks for with `redirect`; `ReauthenticationRequired` remains a
303 for the HTML path and a 403 + `redirect` for the JSON path.

### Surfaces answer explicitly: bound or unsupported

Every action reachable on at least one surface is registered on every shell.
A surface that does not carry the action (no binding) gets an explicit stub
instead of being skipped, so a call is never a bare 404 / "unknown tool" /
"unknown command". All stubs answer the semantic error `unsupported_surface`,
whose details name the action and the surface:

| Surface | Stub address | Wire answer |
|---|---|---|
| REST | `GET`/`POST /_agentplane/unsupported/rest/<token>` | HTTP 501 + error envelope |
| MCP | tool `unsupported__<token>` | tool error carrying `unsupported_surface` |
| CLI | `unsupported <token>` | exit code 8 |
| Web | `GET /_agentplane/unsupported/web/<token>` | HTTP 501 page |

`<token>` is the action id with every character outside `[A-Za-z0-9_-]`
replaced by `_`; those addresses are reserved by the framework.
`Application.surface_manifest()` returns the typed manifest: for each exposed
action and each surface it states whether the entry is bound (and at which
address) or an unsupported stub. `ActionSpec.surfaces` remains the declaration
that guards real bindings; the manifest is derived from the specs, not a second
source of truth. An action with no binding at all is not exposed and has no
manifest rows.

### One ActionSpec, one contract, per-surface projections

REST OpenAPI operations are generated from the same `ActionSpec` as MCP tools:
the FastAPI route takes a `Request` and returns a `Response`, so its
`openapi_extra` carries `requestBody` = `spec.input.protocol_schema()`, the
success response documenting `spec.output` (when it implements
`protocol_schema()`), and `x-agentplane-action` for matching the generated
document back to the declaration. The MCP tool's `inputSchema` is the same
projection minus the fields a `McpBinding` marks `sensitive_fields` -- MCP must
not carry credentials or secret-grade data, REST may. E1 only fixes the value V;
the wire formats stay each protocol's own.

### Applications in this repository

The framework is what is published; the applications that use it ship beside
it, each as its own in-repo distribution (not on an index).

| Path | Distribution | What it is |
|---|---|---|
| `apps/console/` | `rhosocial-agentplane-console` | the management console: organisation, access, application catalogue, audit; web pages plus `/api/v1` |
| `examples/service_desk/` | (example) | the reference application: one expense workflow through REST, Web, MCP and CLI |
| `deploy/keycloak/`, `deploy/stack/` | (configuration) | the Keycloak baseline and the single-tenant identity stack |
| `deploy/profiles/` | (configuration) | `unified` and `independent` deployment profiles of console + identity stack |

The console reads the identity database that the python-user application
initialises, pulls each domain application's `/.well-known/agent-app.json`, and
renders its widget declarations. Its pages are framework-neutral
(`pages.py`) with the FastAPI adapter beside them (`fastapi.py`), so another
web framework only adds another adapter module. `apps/console/README.md`
documents the configuration, the permission names and the REST surface.

## License

Apache-2.0
