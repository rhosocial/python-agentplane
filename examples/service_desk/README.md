# Service Desk — a reference application for the four shells

An "enterprise service desk" small enough to read in one sitting: employees file
expenses, approvers decide them within their department, and an HR webhook
offboards people. Every use case is one `AsyncAction`; every shell reaches the
same objects.

## What the example proves

| Claim | Where to look | How it shows up |
|---|---|---|
| One declaration per action | `app.py` | `ActionSpec` carries id, scopes, effect, input model and the REST/CLI/MCP/Web bindings. There is no second route table, no `action_*` method and no reflection. |
| One action, four audiences | `actions.py` | `ListExpenses` answers `GET /expenses`, `expenses list` and `expenses_list` with the same payload (REST and CLI are asserted equal); the browser page composes that same action (`RenderDeskPage`) and adds only the CSRF echo. |
| Typed I/O on every inbound path | `actions.py` | Pydantic input models own the rules (positive amount, ISO-4217 shape, decision vocabulary). The same `protocol_schema()` becomes the MCP tool `inputSchema` and the CLI flags. |
| Authorization is a surface concern | `app.py` | Scopes are declared on the spec; `AccessFeature` enforces them. The action never checks "may this caller read". |
| Identity-specific answers | `ListExpenses` | A requester sees their own rows; a holder of `expense.approve` sees the whole department. Same action, same store, different query. |
| Domain errors, shell-mapped | `store.py`, `actions.py` | `separation_of_duty` is 403 in REST **and** a stable error code; `not_found` is 404 in REST, exit 4 in the CLI, a tool error in MCP. The action knows none of those numbers. |
| A second credential scheme, same identity model | `app.py` | The HR webhook is admitted by HMAC-SHA256 over the raw body and resolves to a machine `Principal`; no bearer token exists on that surface. |
| One shared state across shells | `store.py` | A dict behind one `asyncio.Lock`. With one store injected into both (as the tests do), an expense created over REST is on the CLI's next list and on the browser page. |

## Layout

```
examples/service_desk/
├── __init__.py            package, re-exports ServiceDeskApp and main
├── __main__.py            python -m examples.service_desk
├── store.py               Expense, ExpenseStore, domain errors (no database)
├── actions.py             input models and the five AsyncActions
├── app.py                 ActionSpecs, surfaces, three deployment shapes
├── templates/
│   ├── base.html          minimal layout
│   └── expenses.html      the list page and the create form
└── README.md
```

## Seeded data

Directory (subject → department): `alice`, `bob`, `dana` in `engineering`,
`carol` in `sales`.

| Expense | Requester | Department | Amount | Status |
|---|---|---|---|---|
| `exp-1001` | alice | engineering | 120.00 CNY | pending |
| `exp-1002` | dana | engineering | 45.50 CNY | approved (by bob) |
| `exp-1003` | carol | sales | 900.00 CNY | pending |

Tokens (`Authorization: Bearer …`), all dev-only:

| Token | Subject | Scopes |
|---|---|---|
| `alice-token` | alice | `expense.expenses:read`, `:write` |
| `bob-token` | bob | `:read`, `:write`, `:approve` |
| `carol-token` | carol | `:read`, `:write`, `:approve` |
| `dana-token` | dana | `:read`, `:write` |

The permissions are spelled `expense.expenses:read` / `:write` / `:approve`
because the framework's scope grammar is `<service>.<resource>:<action>`
(`validate_scope`); `expense.read` would be refused when the spec is built.

## Run it

Everything below assumes the repository root and the project virtual
environment (`web`, `pydantic` and `mcp` extras installed).

### REST + Web (FastAPI)

```powershell
.venv3.15\Scripts\uvicorn.exe --factory examples.service_desk.app:ServiceDeskApp.fastapi --port 8000
```

```powershell
# bob is an approver: the whole engineering department
Invoke-RestMethod http://127.0.0.1:8000/expenses -Headers @{ Authorization = "Bearer bob-token" }

# alice is a requester: only her own rows (same action)
Invoke-RestMethod http://127.0.0.1:8000/expenses -Headers @{ Authorization = "Bearer alice-token" }

# create, then decide (bob may decide alice's expense; alice may not)
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/expenses `
  -Headers @{ Authorization = "Bearer alice-token" } -ContentType "application/json" `
  -Body '{"amount":"88.50","currency":"CNY","purpose":"Airport taxi"}'

Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/expenses/exp-1001/decision `
  -Headers @{ Authorization = "Bearer bob-token" } -ContentType "application/json" `
  -Body '{"decision":"approve","note":"within budget"}'
```

Open <http://127.0.0.1:8000/desk> for the page: the list plus a create form.

The HR webhook signs the *bytes*, so build the signature from the exact body:

```powershell
$body = '{"employee_id":"carol"}'
$hm = [System.Security.Cryptography.HMACSHA256]::new(
  [Text.Encoding]::UTF8.GetBytes("service-desk-demo-hr-secret"))
$sig = "sha256=" + [Convert]::ToHexString($hm.ComputeHash(
  [Text.Encoding]::UTF8.GetBytes($body))).ToLower()
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/webhooks/offboarding `
  -Body $body -Headers @{ "X-Hub-Signature-256" = $sig }
```

### CLI

```powershell
python -m examples.service_desk --token alice-token expenses list
python -m examples.service_desk --token bob-token expenses list --json
python -m examples.service_desk --token alice-token expenses create `
  --amount 88.50 --currency CNY --purpose "Airport taxi" --json
python -m examples.service_desk --token bob-token expenses decide `
  --expense-id exp-1001 --decision approve --note "within budget" --json
```

`--token` belongs to the root parser, so it comes before the command. Without
`--json` the `list` command uses its per-action renderer (a small table); JSON
mode always prints the payload unchanged, which is what the REST-equality test
compares.

### MCP

```powershell
.venv3.15\Scripts\python.exe -c "from examples.service_desk.app import ServiceDeskApp; ServiceDeskApp.mcp_server().run()"
```

That is a stdio server with three tools — `expenses_list`, `expenses_create`,
`expenses_decide` — whose input schemas come from the same Pydantic models the
CLI and REST paths use. Point an MCP host at it with the interpreter's absolute
path and this repository as the working directory.

## Deliberate trade-offs

* **In-memory store, no database.** `ExpenseStore` is a dict behind one
  `asyncio.Lock`, seeded on every build. It exists so the four shells share one
  piece of state without dragging an ORM, a schema and a connection pool into a
  demo. A production shape would put the same methods behind ActiveRecord and
  keep the actions unchanged. Because it is process-local, each process starts
  from the same seed: the REST/Web app keeps what its requests wrote, while two
  `python -m examples.service_desk` runs do not see each other's expenses.
  `ServiceDeskApp.application(store=...)` is how a host — and these tests —
  gives several shells one instance.
* **One track.** Every action is an `AsyncAction`; FastAPI, the async CLI and the
  MCP server all accept an async application, so there is no synchronous twin to
  write. A deployment that also needs Flask or the sync CLI would add the
  `X` / `AsyncX` pair the framework's topology rule describes.
* **`idempotent=True` on the decision.** Repeating the *same* decision returns the
  same record; the opposite decision is a `conflict`. That is a choice, not a
  framework rule.
* **Dev credentials in code.** `TOKENS` and `HR_WEBHOOK_SECRET` are constants so
  the commands above reproduce byte for byte. Both move to a secret store in a
  real deployment, and the resolver becomes JWKS/Keycloak verification.
* **One surface per action.** A mounted action has exactly one surface, so
  REST, CLI and MCP share `api` (bearer) while the browser pages use `web` and
  the webhook uses `webhook`. That is why the web pages are declared with their
  own specs instead of adding a `web` binding to the machine specs.

## Framework gaps this example works around (nothing in `src/` was changed)

1. **The web shell carries no credential and sets no identity.** It builds a
   bare `ActionContext`, so a page action would fail every scope check. The
   `web` surface therefore configures `anonymous_principal` — the framework's
   development-only fallback — and the browser acts as `bob`. That is a demo
   seam, not a session layer: it logs a warning per request, and a deployment
   puts a real session (or the delegated-link pages) in front of the web shell
   and removes the fallback.
2. **The web shell does not parse the declared input model.** REST, MCP and the
   CLI pass `ctx.input` as the parsed model; the web shell leaves the raw form
   mapping. `DeskInput.coerce` accepts either, so the action body stays free of
   protocol facts.
3. **No channel from `ctx.transport` into a template.** The CSRF token the form
   must echo lives in `ctx.transport["http"]["csrf"]`, which a template cannot
   reach. `RenderDeskPage` reuses `ListExpenses` and adds `csrf_token` to the
   page payload; the machine protocols keep calling `ListExpenses` and never see
   the field.
4. **The form's CSRF echo would otherwise pollute the tool schema.** A web form
   POSTs `csrf_token`, which a strict input model rejects. The page spec uses
   `CreateExpenseForm` (same fields plus the echo) and its own `CreateExpense`
   instance; the class, and therefore the logic, is shared.
5. **`WebBinding` cannot post/redirect/get.** A successful form submission
   answers with the generic payload page instead of a 303 back to `/desk`, so a
   browser refresh re-submits. A real application would redirect, but the
   binding has no "next" field and the shell does not express one.
6. **Pydantic `ValueError` details are not JSON-serialisable.** A field validator
   that raises `ValueError` leaves the exception object in `ctx`, and the REST
   shell's `JSONResponse` then fails while serialising a 422 (the client would
   see a 500). The amount rule raises the framework's own `ValidationError`
   instead, which propagates unnested.
7. **`CliBinding.exit_codes` is declared but not consulted** by the CLI shell, so
   `separation_of_duty` / `offboarded` exit 1 while `not_found` exits 4. The
   semantic code is still printed on stderr and, with `--json`, on stdout.
8. **MCP over stdio has no credential.** `mcp_server()` therefore passes
   `DEV_APPROVER` as the `api` surface's fallback; the REST/CLI app built by
   `fastapi()` and `cli_shell()` keeps `api_anonymous=None`, so an
   unauthenticated request is a 401 (asserted in the tests).

## Tests

```powershell
.venv3.15\Scripts\python.exe -m pytest tests/examples/test_service_desk.py -q
```

Nineteen tests cover: REST/CLI payload equality for one principal; the declared
scope vocabulary; requester vs approver visibility; the `status` filter and an
invalid one; a refused unauthenticated REST call; separation of duty; a second
approver succeeding idempotently; the opposite decision afterwards conflicting;
an approver crossing departments; an unknown id; a zero amount; an unsigned and
a wrongly-signed webhook; an offboarded user being unable to create or decide;
the web page rendering an expense created over REST; the web form creating one;
a CSRF-less form being refused; and MCP tool registration with its input schemas
(the SDK mount is skipped with a reason when the `mcp` extra is missing, while
the inventory assertion still runs).
