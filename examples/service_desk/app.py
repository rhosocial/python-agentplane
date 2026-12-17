# examples/service_desk/app.py

"""Assembly of the service-desk reference application.

One :class:`AsyncApplication` holds every ``ActionSpec``; each shell mounts the
ones it can carry. The application itself starts nothing — ``fastapi()`` and
``mcp_server()`` are the two deployment shapes, and ``cli_shell()`` builds the
third. Web is not a separate application: it mounts the same instance.

Surfaces, and why there are three of them:

``api``
    REST + CLI + MCP. Bearer only: a request without a credential is refused.
``web``
    The two browser pages. The framework's web shell builds a bare
    ``ActionContext`` — no credential, no identity — so this surface carries
    ``anonymous_principal``, the framework's development-only fallback. See
    ``README.md`` for why that is a demo seam and not a session layer.
``webhook``
    The HR callback. Its verifier is an HMAC over the raw body, so this surface
    accepts no bearer at all.
"""

from __future__ import annotations

import hashlib
import hmac
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from rhosocial.agentplane import (
    AccessConfig,
    ActionSpec,
    AsyncApplication,
    AsyncContainer,
    AsyncMountedAction,
    CliBinding,
    LoggingConfig,
    McpBinding,
    Principal,
    RestBinding,
    WebBinding,
)
from rhosocial.agentplane.security.async_ import AsyncInMemoryUserDirectory
from rhosocial.agentplane.shell.cli.async_ import AsyncCliShell
from rhosocial.agentplane.shell.web.base import environment
from rhosocial.agentplane.surfaces.async_ import arest_surface

from .actions import (
    APPROVE,
    HR_BRIDGE_SUBJECT,
    READ,
    WRITE,
    CreateExpense,
    CreateExpenseForm,
    CreateExpenseInput,
    DecideExpense,
    DecideExpenseInput,
    ListExpenses,
    ListExpensesInput,
    OffboardEmployee,
    RenderDeskPage,
)
from .store import ExpenseStore

TITLE = "Service Desk"

#: The Jinja directory holding ``base.html`` and ``expenses.html``.
TEMPLATES = Path(__file__).resolve().parent / "templates"

#: Demo signing secret for the HR webhook. A deployment reads this from its
#: secret store and rotates it; a reference application hard-codes one so the
#: signature in the README can be reproduced byte for byte.
HR_WEBHOOK_SECRET = "service-desk-demo-hr-secret"

#: Bearer credential -> principal. ``AsyncInMemoryUserDirectory`` is the
#: framework's dev resolver; a deployment swaps in JWKS/Keycloak verification
#: and the actions do not change.
TOKENS: Mapping[str, Principal] = {
    "alice-token": Principal("alice", frozenset({READ, WRITE})),
    "bob-token": Principal("bob", frozenset({READ, WRITE, APPROVE})),
    "carol-token": Principal("carol", frozenset({READ, WRITE, APPROVE})),
    "dana-token": Principal("dana", frozenset({READ, WRITE})),
}

#: Who a browser acts as. Bob is an approver in engineering, so the page shows
#: the whole department instead of an empty own-list.
WEB_VIEWER = Principal("bob", frozenset({READ, WRITE, APPROVE}))

#: Who the stdio MCP demo acts as. The MCP transport carries no credential
#: under stdio, so ``mcp_server()`` passes this as the api surface's fallback.
DEV_APPROVER = Principal("bob", frozenset({READ, WRITE, APPROVE}))


class HrWebhookVerifier:
    """Verify the HR bridge's HMAC-SHA256 over the raw body.

    The framework never learns the signing scheme: the access feature hands this
    object the raw bytes, the signature header and all headers, and takes back a
    principal or ``None``. Any failure — missing prefix, wrong digest — is
    ``None``, which the shell reports as 401.
    """

    def __init__(
        self, secret: str = HR_WEBHOOK_SECRET, *, subject: str = HR_BRIDGE_SUBJECT
    ) -> None:
        self._secret = secret.encode("utf-8")
        self._subject = subject

    async def verify(
        self,
        *,
        payload: bytes,
        signature: str,
        headers: Mapping[str, str],
    ) -> Principal | None:
        if not signature.startswith("sha256="):
            return None
        expected = hmac.new(self._secret, payload, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, signature[7:]):
            return None
        return Principal(self._subject, frozenset())


class ExpenseTable:
    """Human-mode CLI rendering. JSON mode bypasses it entirely."""

    @staticmethod
    def render(payload: Mapping[str, Any]) -> str:
        rows = payload.get("expenses", []) if isinstance(payload, Mapping) else []
        lines = [f"{'ID':<10} {'REQUESTER':<10} {'AMOUNT':>12} {'STATUS':<9} PURPOSE"]
        for row in rows:
            amount = f"{row['amount']} {row['currency']}"
            lines.append(
                f"{row['id']:<10} {row['requester']:<10} {amount:>12} "
                f"{row['status']:<9} {row['purpose']}"
            )
        lines.append(f"{len(rows)} expense(s) for {payload.get('viewer')}")
        return "\n".join(lines)


class ServiceDeskApp:
    """Builders for the one application and its three deployment shapes.

    ``application()`` is the single assembly; everything else mounts it. Passing
    the same ``store`` to two builders gives them one shared state, which is how
    the REST and CLI tests compare answers.
    """

    @classmethod
    def application(
        cls,
        *,
        store: ExpenseStore | None = None,
        api_anonymous: Principal | None = None,
    ) -> AsyncApplication:
        """Assemble the actions and their surfaces.

        ``api_anonymous`` is the framework's development fallback for the
        machine surface; it is ``None`` by default, so REST/CLI/MCP callers must
        present a credential. Only the stdio MCP demo passes one.
        """
        state = store or ExpenseStore.seeded()
        list_expenses = ListExpenses(state)
        create_expense = CreateExpense(state)
        create_form = CreateExpense(state, input_model=CreateExpenseForm)
        decide_expense = DecideExpense(state)
        resolver = AsyncInMemoryUserDirectory(TOKENS)
        return AsyncApplication(
            title=TITLE,
            settings=None,
            container=AsyncContainer(),
            actions=(
                AsyncMountedAction(spec=cls.list_spec(list_expenses), surface="api"),
                AsyncMountedAction(spec=cls.create_spec(create_expense), surface="api"),
                AsyncMountedAction(spec=cls.decide_spec(decide_expense), surface="api"),
                AsyncMountedAction(
                    spec=cls.desk_spec(RenderDeskPage(list_expenses)), surface="web"
                ),
                AsyncMountedAction(spec=cls.create_form_spec(create_form), surface="web"),
                AsyncMountedAction(
                    spec=cls.offboarding_spec(OffboardEmployee(state)), surface="webhook"
                ),
            ),
            surfaces={
                "api": arest_surface(
                    access=AccessConfig(resolver=resolver, anonymous_principal=api_anonymous),
                    logging=LoggingConfig(),
                    name="api",
                ),
                "web": arest_surface(
                    access=AccessConfig(resolver=resolver, anonymous_principal=WEB_VIEWER),
                    logging=LoggingConfig(),
                    name="web",
                ),
                "webhook": arest_surface(
                    access=AccessConfig(
                        credential="hmac",
                        hmac_verifier=HrWebhookVerifier(),
                    ),
                    logging=LoggingConfig(),
                    name="webhook",
                ),
            },
        )

    # --- one declaration per action, shared by every shell ------------------

    @classmethod
    def list_spec(cls, action: ListExpenses) -> ActionSpec:
        """``GET /expenses``, ``expenses list``, ``expenses_list``."""
        return ActionSpec(
            id="expenses.list",
            action=action,
            track="async",
            summary="List the expenses this caller may see",
            input=ListExpensesInput,
            scopes=frozenset({READ}),
            surfaces=frozenset({"rest", "cli", "mcp"}),
            rest=RestBinding(path="/expenses", method="GET"),
            cli=CliBinding(
                command=("expenses", "list"),
                help="list expenses (own, or the department for an approver)",
                render=ExpenseTable.render,
            ),
            mcp=McpBinding(
                tool="expenses_list",
                title="List expenses",
                description="List expenses visible to the calling principal.",
                read_only_hint=True,
            ),
        )

    @classmethod
    def create_spec(cls, action: CreateExpense) -> ActionSpec:
        """``POST /expenses``, ``expenses create``, ``expenses_create``."""
        return ActionSpec(
            id="expenses.create",
            action=action,
            track="async",
            summary="Create an expense for the calling principal",
            input=CreateExpenseInput,
            scopes=frozenset({WRITE}),
            effect="write",
            idempotent=False,
            surfaces=frozenset({"rest", "cli", "mcp"}),
            rest=RestBinding(path="/expenses", method="POST", status=201),
            cli=CliBinding(command=("expenses", "create"), help="create an expense"),
            mcp=McpBinding(
                tool="expenses_create",
                title="Create an expense",
                description="Record a new pending expense for the calling principal.",
                destructive_hint=False,
            ),
        )

    @classmethod
    def decide_spec(cls, action: DecideExpense) -> ActionSpec:
        """``POST /expenses/{expense_id}/decision``, ``expenses decide``, ``expenses_decide``."""
        return ActionSpec(
            id="expenses.decide",
            action=action,
            track="async",
            summary="Approve or reject an expense",
            input=DecideExpenseInput,
            scopes=frozenset({APPROVE}),
            effect="write",
            # Repeating the same decision changes nothing and answers the same
            # record; the opposite decision is a conflict.
            idempotent=True,
            surfaces=frozenset({"rest", "cli", "mcp"}),
            rest=RestBinding(path="/expenses/{expense_id}/decision", method="POST"),
            cli=CliBinding(command=("expenses", "decide"), help="approve or reject an expense"),
            mcp=McpBinding(
                tool="expenses_decide",
                title="Decide an expense",
                description="Approve or reject one pending expense (never your own).",
            ),
        )

    @classmethod
    def desk_spec(cls, action: RenderDeskPage) -> ActionSpec:
        """``GET /desk``: the browser's list page, rendered through ``expenses.html``."""
        return ActionSpec(
            id="expenses.desk",
            action=action,
            track="async",
            summary="Render the service-desk list page",
            input=ListExpensesInput,
            scopes=frozenset({READ}),
            surfaces=frozenset({"web"}),
            web=WebBinding(path="/desk", method="GET", template="expenses.html"),
        )

    @classmethod
    def create_form_spec(cls, action: CreateExpense) -> ActionSpec:
        """``POST /desk/expenses``: the form target.

        The same :class:`CreateExpense` *class* as ``expenses.create``, built for
        the web shape: its input model accepts the CSRF echo, which must not
        appear in a machine tool schema. One ``run`` method serves both.
        """
        return ActionSpec(
            id="expenses.create_form",
            action=action,
            track="async",
            summary="Create an expense from the browser form",
            input=CreateExpenseForm,
            scopes=frozenset({WRITE}),
            effect="write",
            idempotent=False,
            surfaces=frozenset({"web"}),
            web=WebBinding(path="/desk/expenses", method="POST"),
        )

    @classmethod
    def offboarding_spec(cls, action: OffboardEmployee) -> ActionSpec:
        """``POST /webhooks/offboarding``: the HR callback."""
        return ActionSpec(
            id="employees.offboard",
            action=action,
            track="async",
            summary="Offboard an employee (HR webhook)",
            effect="write",
            idempotent=True,
            surfaces=frozenset({"rest"}),
            rest=RestBinding(
                path="/webhooks/offboarding",
                method="POST",
                raw_body=True,
                body_limit_bytes=4096,
                body_timeout_seconds=2.0,
            ),
        )

    # --- deployment shapes --------------------------------------------------

    @classmethod
    def fastapi(cls, *, store: ExpenseStore | None = None) -> FastAPI:
        """The REST + Web app, ready for ``uvicorn``."""
        application = cls.application(store=store)
        app = FastAPI(title=TITLE)
        application.mount_rest(app)
        application.mount_web(app, templates=environment(TEMPLATES))
        return app

    @classmethod
    def mcp_server(cls, *, store: ExpenseStore | None = None, name: str = TITLE) -> Any:
        """The MCP server, with the development fallback identity (stdio has no credential)."""
        from mcp.server.mcpserver import MCPServer

        server = MCPServer(name)
        cls.application(store=store, api_anonymous=DEV_APPROVER).mount_mcp(server)
        return server

    @classmethod
    def cli_shell(
        cls,
        *,
        store: ExpenseStore | None = None,
        out: Any = None,
        err: Any = None,
    ) -> AsyncCliShell:
        """The async CLI, mounted on the same application."""
        shell = AsyncCliShell(
            prog="service-desk",
            description=TITLE,
            out=out,
            err=err,
        )
        cls.application(store=store).mount_async_cli(shell)
        return shell


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point: ``python -m examples.service_desk --token alice-token expenses list``."""
    return ServiceDeskApp.cli_shell().execute(argv)
