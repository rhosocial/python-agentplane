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

**Planning only — no code yet.** The framework API is deliberately being
*harvested* from a second real instance instead of designed in the abstract:
`python-github-actions-tracker` is the first instance; `python-email-tracker`
mirrors its layering as the second. Extraction starts once the second
instance's surface converges (planned at its P2), after which
`python-github-actions-tracker` migrates onto the framework as the acceptance
test. See `AGENTS.md` and the local working plans.

`python-agentplane` will also absorb `python-mcpserver` (JWT/JWKS verification,
scope enforcement promoted to shared framework-core concerns for all four
ends) after its last 1.0-line release. The platform's OAuth 2.1 issuer is
**Keycloak** (local Docker deployment) — the self-hosted `python-authserver`
project was sealed on 2026-11-06 in favor of it.

## License

Apache-2.0
