# examples/service_desk/actions.py

"""The use cases of the service desk.

**One track only.** Every Action here is an :class:`AsyncAction` and every input
model is protocol-neutral, so one set of actions serves FastAPI, the async CLI
and the MCP server. A synchronous deployment (Flask / sync CLI) would need the
``X`` / ``AsyncX`` pair the framework's topology rule describes; this example
deliberately shows that an async-only application does not pay for a twin.

**Permissions.** The framework's scope shape is ``<service>.<resource>:<action>``
(``validate_scope``), so the three permissions are spelled
``expense.expenses:read`` / ``:write`` / ``:approve``. They are declared on the
``ActionSpec`` in ``app.py`` — not checked by hand inside the actions.

Validation lives in the models below (Pydantic ``[pydantic]`` extra), never in
the action bodies: the actions only decide *which* facts to read and write.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal, TypeVar

from pydantic import Field, field_validator

from rhosocial.agentplane.action.async_ import AsyncAction
from rhosocial.agentplane.context import ActionContext
from rhosocial.agentplane.errors import NotFound, PermissionDenied, ValidationError
from rhosocial.agentplane.extras.pydantic import PydanticInput

from .store import ExpenseStore, OffboardedEmployee

#: The three permissions this application declares.
READ = "expense.expenses:read"
WRITE = "expense.expenses:write"
APPROVE = "expense.expenses:approve"

#: The subject the HR webhook's machine credential resolves to.
HR_BRIDGE_SUBJECT = "hr-bridge"


class CrossDepartment(PermissionDenied):
    """An approver reached outside their own department."""

    code = "cross_department"


InputT = TypeVar("InputT", bound="DeskInput")


class DeskInput(PydanticInput):
    """Input contract of this example.

    Adds one thing to :class:`PydanticInput`: :meth:`coerce` accepts either the
    already-parsed model (REST, MCP, CLI) or the raw mapping the FastAPI web
    shell leaves in ``ctx.input``. That shell builds the context before parsing,
    so a page action has to ask its own model to parse — the model still owns
    every rule; the action only names the model it expects.
    """

    @classmethod
    def coerce(cls: type[InputT], value: Any) -> InputT:
        if isinstance(value, cls):
            return value
        return cls.from_protocol_data(value or {})


class ListExpensesInput(DeskInput):
    """Filters for the list. No field names the caller: identity comes from the credential."""

    status: Literal["pending", "approved", "rejected"] | None = Field(
        default=None,
        description="Only expenses in this state; omit for all states.",
    )


class CreateExpenseInput(DeskInput):
    """A new expense. The requester is ``ctx.identity.subject``, never a field."""

    amount: str = Field(
        pattern=r"^(?:0|[1-9]\d{0,8})(?:\.\d{1,2})?$",
        description="Decimal string in the expense currency, e.g. '120.00'.",
        examples=["120.00"],
    )
    currency: str = Field(
        default="CNY",
        pattern=r"^[A-Z]{3}$",
        description="ISO 4217 code, three upper-case letters.",
    )
    purpose: str = Field(min_length=1, max_length=200, description="What the money is for.")

    @field_validator("amount")
    @classmethod
    def amount_must_be_positive(cls, value: str) -> str:
        """Reject zero; the pattern already rejects negatives and malformed input.

        The rule raises the framework's semantic ``ValidationError`` rather than
        a bare ``ValueError``: Pydantic's own error report carries the raised
        exception object in ``ctx``, which is not JSON-serialisable, and that
        would turn a client's 422 into a 500 in the REST shell.
        """
        if Decimal(value) <= 0:
            raise ValidationError(
                "amount must be greater than zero",
                details={"field": "amount"},
            )
        return value


class CreateExpenseForm(CreateExpenseInput):
    """The web form's input: the same fields plus the CSRF echo.

    The web shell passes every form field to the action, including the hidden
    CSRF token. Keeping that token out of :class:`CreateExpenseInput` is what
    keeps it out of the MCP tool schema and the CLI options; the page spec in
    ``app.py`` declares this model instead, and reuses the same Action object.
    """

    csrf_token: str | None = Field(
        default=None,
        description="CSRF token echoed by the form; the web shell compares it with its cookie.",
    )


class DecideExpenseInput(DeskInput):
    """An approve/reject decision on one expense."""

    expense_id: str = Field(min_length=1, description="The expense to decide.")
    decision: Literal["approve", "reject"] = Field(description="Which way to decide.")
    note: str = Field(default="", max_length=500, description="Free-text rationale.")


@dataclass(frozen=True)
class OffboardingRequest:
    """The HR webhook payload, parsed from the raw bytes.

    A webhook body is attacker-controlled bytes and the HMAC covers exactly
    those bytes, so the action reads the raw body and hands it to this model.
    Parsing and validation live here, not in the action and not in the shell.
    """

    employee_id: str

    @classmethod
    def from_bytes(cls, payload: bytes) -> OffboardingRequest:
        try:
            raw = json.loads(payload)
        except (TypeError, ValueError) as exc:
            raise ValidationError("offboarding payload is not JSON") from exc
        if not isinstance(raw, dict):
            raise ValidationError("offboarding payload must be a JSON object")
        unknown = set(raw) - {"employee_id"}
        if unknown:
            raise ValidationError(
                f"unknown fields: {sorted(unknown)}",
                details={"fields": sorted(unknown)},
            )
        employee_id = raw.get("employee_id")
        if not isinstance(employee_id, str) or not employee_id.strip():
            raise ValidationError("employee_id is required", details={"field": "employee_id"})
        return cls(employee_id=employee_id.strip())


class ListExpenses(AsyncAction):
    """List what this caller may see.

    A caller holding ``expense.approve`` sees the whole department; everybody
    else sees only their own expenses. The optional ``status`` filter narrows
    either view.
    """

    def __init__(self, store: ExpenseStore) -> None:
        self._store = store

    async def run(self, ctx: ActionContext) -> dict[str, Any]:
        identity = ctx.require_identity()
        request = ListExpensesInput.coerce(ctx.input)
        department = self._store.department_of(identity.subject)
        if identity.has_scope(APPROVE):
            rows = await self._store.list_for_department(department, status=request.status)
            scope = "department"
        else:
            rows = await self._store.list_for_requester(identity.subject, status=request.status)
            scope = "own"
        return {
            "viewer": identity.subject,
            "department": department,
            "scope": scope,
            "count": len(rows),
            "expenses": [expense.as_dict() for expense in rows],
        }


class CreateExpense(AsyncAction):
    """Record an expense for the caller.

    Refuses an offboarded subject before touching the store: offboarding is a
    directory fact, and the credential may still be perfectly valid.

    ``input_model`` names the shape this instance expects. The machine protocols
    get :class:`CreateExpenseInput`; the browser form reuses this same class with
    :class:`CreateExpenseForm`, whose only difference is the CSRF echo. The
    business logic — the part that must exist once — is untouched.
    """

    def __init__(
        self,
        store: ExpenseStore,
        *,
        input_model: type[CreateExpenseInput] = CreateExpenseInput,
    ) -> None:
        self._store = store
        self._input_model = input_model

    async def run(self, ctx: ActionContext) -> dict[str, Any]:
        identity = ctx.require_identity()
        if await self._store.is_offboarded(identity.subject):
            raise OffboardedEmployee(
                f"{identity.subject} has been offboarded",
                details={"subject": identity.subject},
            )
        request = self._input_model.coerce(ctx.input)
        expense = await self._store.create(
            requester=identity.subject,
            department=self._store.department_of(identity.subject),
            amount=Decimal(request.amount),
            currency=request.currency,
            purpose=request.purpose,
        )
        return expense.as_dict()


class DecideExpense(AsyncAction):
    """Approve or reject one expense.

    Two refusals are policy, not existence:

    * separation of duty (the requester cannot decide) — raised by the store,
      under the same lock as the write, with code ``separation_of_duty``;
    * cross-department approval — raised here, before the store is asked, with
      code ``cross_department``.

    An unknown id is :class:`~rhosocial.agentplane.errors.NotFound`, which each
    shell maps to its own "no such thing" answer (REST 404, CLI exit 4, MCP tool
    error) without the action knowing any of those numbers.
    """

    def __init__(self, store: ExpenseStore) -> None:
        self._store = store

    async def run(self, ctx: ActionContext) -> dict[str, Any]:
        identity = ctx.require_identity()
        if await self._store.is_offboarded(identity.subject):
            raise OffboardedEmployee(
                f"{identity.subject} has been offboarded",
                details={"subject": identity.subject},
            )
        request = DecideExpenseInput.coerce(ctx.input)
        department = self._store.department_of(identity.subject)
        record = await self._store.find(request.expense_id)
        if record is None:
            raise NotFound(
                f"no expense {request.expense_id!r}",
                details={"expense_id": request.expense_id},
            )
        if record.requester != identity.subject and record.department != department:
            raise CrossDepartment(
                "an approver may only decide expenses of their own department",
                details={
                    "expense_id": record.id,
                    "department": record.department,
                    "approver_department": department,
                },
            )
        decided = await self._store.decide(
            request.expense_id,
            decider=identity.subject,
            decision=request.decision,
            note=request.note,
        )
        return decided.as_dict()


class RenderDeskPage(AsyncAction):
    """The browser's list page: :class:`ListExpenses` plus the CSRF echo.

    The framework's web shell has no channel from ``ctx.transport`` into a
    template, and the create form must carry the double-submit token. This page
    action therefore reuses the list action and adds the token to its payload.
    The machine protocols keep calling :class:`ListExpenses` directly, so their
    payload never grows a web field.
    """

    def __init__(self, list_expenses: ListExpenses) -> None:
        self._list_expenses = list_expenses

    async def run(self, ctx: ActionContext) -> dict[str, Any]:
        payload = await self._list_expenses.run(ctx)
        http = ctx.transport.get("http", {})
        csrf = http.get("csrf", {}) if isinstance(http, dict) else {}
        payload["csrf_token"] = csrf.get("cookie") or ""
        return payload


class OffboardEmployee(AsyncAction):
    """The HR webhook: mark an employee as gone.

    Reached only through the HMAC surface, whose verifier resolves the machine
    credential to :data:`HR_BRIDGE_SUBJECT`. The action still checks the
    subject: a surface misconfiguration must not turn this into "any caller who
    can sign anything".
    """

    def __init__(self, store: ExpenseStore) -> None:
        self._store = store

    async def run(self, ctx: ActionContext) -> dict[str, Any]:
        identity = ctx.require_identity()
        if identity.subject != HR_BRIDGE_SUBJECT:
            raise PermissionDenied(
                "the offboarding webhook accepts only the HR bridge credential",
                details={"subject": identity.subject},
            )
        payload = ctx.input if isinstance(ctx.input, (bytes, bytearray)) else b""
        request = OffboardingRequest.from_bytes(bytes(payload))
        await self._store.offboard(request.employee_id)
        return {
            "employee_id": request.employee_id,
            "offboarded": True,
            "by": identity.subject,
        }
