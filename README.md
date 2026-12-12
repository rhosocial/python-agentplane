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
      `agentplane-admin`) ← *A0.1–A0.5 and A1.1 landed on `feature/c-layer`*
- [ ] **A1.2** — Web shell (SSR safety pages, CSRF, delegated action links)
- [ ] **U1/U2** — python-user application shape (REST+CLI → Web; app-side plans
      live in the python-user repo)
- [ ] **A2** — provisioning and Keycloak rollout (the MCP shell and
      `AsyncKeycloakResolver` already landed in A1.1)
- [ ] tracker migration onto the framework = acceptance test; mcpserver
      deprecated after an observation period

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

## License

Apache-2.0
