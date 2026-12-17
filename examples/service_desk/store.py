# examples/service_desk/store.py

"""In-memory expense store for the service-desk reference application.

No database, no ORM, no migrations: a dict behind one :class:`asyncio.Lock`,
seeded with three expenses and a small department directory. It exists so the
four shells act on one shared piece of state, and so the invariants the example
is about live in a single short module:

* **separation of duty** — the requester of an expense may not decide it;
* **offboarding** — a subject the HR webhook has removed may not act at all;
* **money is decimal** — amounts are :class:`~decimal.Decimal` in the store and
  leave it as fixed-point strings, never as JSON floats.

The store is the only mutable object in the example. Actions hold a reference
to it and keep no state of their own.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any, Literal

from rhosocial.agentplane.errors import NotFound, PermissionDenied, StateConflict

#: The three states an expense can be in. ``pending`` is the only decidable one.
Status = Literal["pending", "approved", "rejected"]

PENDING: Status = "pending"
APPROVED: Status = "approved"
REJECTED: Status = "rejected"

#: The decision word as it travels on the wire -> the status it produces.
DECISION_STATUS: Mapping[str, Status] = {"approve": APPROVED, "reject": REJECTED}

#: Department reported for a subject the directory does not know.
UNASSIGNED = "unassigned"


class SeparationOfDuty(PermissionDenied):
    """The requester of an expense may not decide it.

    A :class:`~rhosocial.agentplane.errors.PermissionDenied` (REST 403) with its
    own stable code, because "you are allowed to approve, just not this one" is
    a different answer from "you may not approve at all".
    """

    code = "separation_of_duty"


class OffboardedEmployee(PermissionDenied):
    """The subject has been offboarded and may no longer create or decide."""

    code = "offboarded"


@dataclass(frozen=True)
class Expense:
    """One expense record. Immutable: a decision replaces the record."""

    id: str
    requester: str
    department: str
    amount: Decimal
    currency: str
    purpose: str
    status: Status = PENDING
    decided_by: str | None = None
    note: str = ""

    def as_dict(self) -> dict[str, Any]:
        """The wire shape. ``amount`` is a fixed-point string, never a float."""
        return {
            "id": self.id,
            "requester": self.requester,
            "department": self.department,
            "amount": f"{self.amount:.2f}",
            "currency": self.currency,
            "purpose": self.purpose,
            "status": self.status,
            "decided_by": self.decided_by,
            "note": self.note,
        }


class ExpenseStore:
    """Process-local expenses plus the directory facts actions need.

    Every read and write takes the store's one lock, so a list cannot observe a
    half-applied decision and an id cannot be minted twice. The lock is created
    in ``__init__`` and is never contended for long: the critical sections are
    dictionary operations.
    """

    def __init__(
        self,
        *,
        expenses: Iterable[Expense] = (),
        directory: Mapping[str, str] | None = None,
        offboarded: Iterable[str] = (),
    ) -> None:
        self._lock = asyncio.Lock()
        self._expenses = {expense.id: expense for expense in expenses}
        self._directory = dict(directory or {})
        self._offboarded = set(offboarded)
        #: The next expense number; ids are ``exp-<n>`` and never reused.
        self._sequence = 1000 + len(self._expenses)

    @classmethod
    def seeded(cls) -> ExpenseStore:
        """The demo data: two engineering expenses and one sales expense."""
        return cls(
            expenses=(
                Expense(
                    id="exp-1001",
                    requester="alice",
                    department="engineering",
                    amount=Decimal("120.00"),
                    currency="CNY",
                    purpose="Conference ticket",
                ),
                Expense(
                    id="exp-1002",
                    requester="dana",
                    department="engineering",
                    amount=Decimal("45.50"),
                    currency="CNY",
                    purpose="Team lunch",
                    status=APPROVED,
                    decided_by="bob",
                    note="within budget",
                ),
                Expense(
                    id="exp-1003",
                    requester="carol",
                    department="sales",
                    amount=Decimal("900.00"),
                    currency="CNY",
                    purpose="Customer visit",
                ),
            ),
            directory={
                "alice": "engineering",
                "bob": "engineering",
                "carol": "sales",
                "dana": "engineering",
            },
        )

    def department_of(self, subject: str) -> str:
        """The subject's department, or :data:`UNASSIGNED`.

        The directory is fixed at construction, so this needs no lock.
        """
        return self._directory.get(subject, UNASSIGNED)

    async def list_for_requester(
        self,
        requester: str,
        *,
        status: str | None = None,
    ) -> list[Expense]:
        """The subject's own expenses, oldest id first."""
        async with self._lock:
            rows = sorted(self._expenses.values(), key=lambda expense: expense.id)
            return [
                expense
                for expense in rows
                if expense.requester == requester and (status is None or expense.status == status)
            ]

    async def list_for_department(
        self,
        department: str,
        *,
        status: str | None = None,
    ) -> list[Expense]:
        """Everything in one department, for a caller who may approve."""
        async with self._lock:
            rows = sorted(self._expenses.values(), key=lambda expense: expense.id)
            return [
                expense
                for expense in rows
                if expense.department == department and (status is None or expense.status == status)
            ]

    async def find(self, expense_id: str) -> Expense | None:
        """One expense, or ``None``. The caller maps that to its own error."""
        async with self._lock:
            return self._expenses.get(expense_id)

    async def create(
        self,
        *,
        requester: str,
        department: str,
        amount: Decimal,
        currency: str,
        purpose: str,
    ) -> Expense:
        """Append a pending expense and return it.

        The amount has already been validated as a positive decimal by the
        input model; the store does not re-validate, it only stores.
        """
        async with self._lock:
            self._sequence += 1
            expense_id = f"exp-{self._sequence}"
            while expense_id in self._expenses:
                self._sequence += 1
                expense_id = f"exp-{self._sequence}"
            expense = Expense(
                id=expense_id,
                requester=requester,
                department=department,
                amount=amount,
                currency=currency,
                purpose=purpose,
            )
            self._expenses[expense_id] = expense
            return expense

    async def decide(
        self,
        expense_id: str,
        *,
        decider: str,
        decision: str,
        note: str = "",
    ) -> Expense:
        """Approve or reject one pending expense, atomically.

        The separation-of-duty check happens under the same lock as the write,
        so it cannot be raced by two decisions on one expense. Repeating the
        *same* decision returns the record unchanged (the action declares
        ``idempotent=True``); a different decision after the fact is a
        :class:`~rhosocial.agentplane.errors.StateConflict`.
        """
        status = DECISION_STATUS[decision]
        async with self._lock:
            expense = self._expenses.get(expense_id)
            if expense is None:
                raise NotFound(
                    f"no expense {expense_id!r}",
                    details={"expense_id": expense_id},
                )
            if expense.requester == decider:
                raise SeparationOfDuty(
                    "the requester of an expense cannot decide it",
                    details={"expense_id": expense_id, "requester": expense.requester},
                )
            if expense.status == status:
                return expense
            if expense.status != PENDING:
                raise StateConflict(
                    f"expense {expense_id!r} is already {expense.status}",
                    details={"expense_id": expense_id, "status": expense.status},
                )
            decided = replace(expense, status=status, decided_by=decider, note=note)
            self._expenses[expense_id] = decided
            return decided

    async def offboard(self, subject: str) -> None:
        """Record that *subject* has left; later writes by them are refused."""
        async with self._lock:
            self._offboarded.add(subject)

    async def is_offboarded(self, subject: str) -> bool:
        """Whether the HR webhook has removed *subject*."""
        async with self._lock:
            return subject in self._offboarded
