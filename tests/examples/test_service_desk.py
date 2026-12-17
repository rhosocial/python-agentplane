# tests/examples/test_service_desk.py

"""The service-desk example, exercised through its shells.

These tests drive the example the way a caller would — HTTP, form, CLI, MCP
registration — and never reach into an action directly. Each test builds a fresh
seeded store, so no test depends on another test's writes.
"""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import re
from typing import Any

import pytest
from fastapi.testclient import TestClient

from examples.service_desk.app import HR_WEBHOOK_SECRET, ServiceDeskApp
from examples.service_desk.store import ExpenseStore

_CSRF_INPUT = re.compile(r'name="csrf_token" value="([^"]+)"')


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _client(store: ExpenseStore) -> TestClient:
    return TestClient(ServiceDeskApp.fastapi(store=store))


def _sign(payload: bytes, secret: str = HR_WEBHOOK_SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()


def _new_expense(purpose: str = "Airport taxi", amount: str = "88.50") -> dict[str, str]:
    return {"amount": amount, "currency": "CNY", "purpose": purpose}


# --- one action, one payload ------------------------------------------------


def test_rest_and_cli_answer_the_same_payload_for_the_same_principal() -> None:
    store = ExpenseStore.seeded()
    client = _client(store)

    rest = client.get("/expenses", headers=_bearer("bob-token"))
    assert rest.status_code == 200

    out = io.StringIO()
    shell = ServiceDeskApp.cli_shell(store=store, out=out)
    assert shell.execute(["--token", "bob-token", "expenses", "list", "--json"]) == 0

    assert json.loads(out.getvalue()) == rest.json()


def test_the_rest_and_cli_paths_share_one_declared_scope_vocabulary() -> None:
    rows = {row["id"]: row for row in ServiceDeskApp.application().inventory()}

    assert rows["expenses.list"]["scopes"] == ["expense.expenses:read"]
    assert rows["expenses.create"]["scopes"] == ["expense.expenses:write"]
    assert rows["expenses.decide"]["scopes"] == ["expense.expenses:approve"]


# --- who sees what ----------------------------------------------------------


def test_two_principals_see_different_lists() -> None:
    client = _client(ExpenseStore.seeded())

    own = client.get("/expenses", headers=_bearer("alice-token")).json()
    department = client.get("/expenses", headers=_bearer("bob-token")).json()

    assert own["scope"] == "own"
    assert {row["id"] for row in own["expenses"]} == {"exp-1001"}

    assert department["scope"] == "department"
    assert department["department"] == "engineering"
    assert {row["id"] for row in department["expenses"]} == {"exp-1001", "exp-1002"}


def test_the_status_filter_narrows_either_view() -> None:
    client = _client(ExpenseStore.seeded())

    approved = client.get("/expenses?status=approved", headers=_bearer("bob-token")).json()
    assert [row["id"] for row in approved["expenses"]] == ["exp-1002"]

    pending = client.get("/expenses?status=pending", headers=_bearer("alice-token")).json()
    assert [row["id"] for row in pending["expenses"]] == ["exp-1001"]


def test_an_unknown_status_is_refused_by_the_input_model() -> None:
    client = _client(ExpenseStore.seeded())

    response = client.get("/expenses?status=lost", headers=_bearer("bob-token"))

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


def test_rest_without_a_credential_is_refused() -> None:
    client = _client(ExpenseStore.seeded())

    response = client.get("/expenses")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"


# --- separation of duty and domain errors -----------------------------------


def test_the_requester_cannot_decide_their_own_expense() -> None:
    client = _client(ExpenseStore.seeded())

    response = client.post(
        "/expenses/exp-1003/decision",
        json={"decision": "approve", "note": "self-approved"},
        headers=_bearer("carol-token"),
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "separation_of_duty"


def test_a_decision_by_another_approver_succeeds_and_is_idempotent() -> None:
    client = _client(ExpenseStore.seeded())
    body = {"decision": "approve", "note": "within budget"}

    first = client.post("/expenses/exp-1001/decision", json=body, headers=_bearer("bob-token"))
    second = client.post("/expenses/exp-1001/decision", json=body, headers=_bearer("bob-token"))

    assert first.status_code == 200
    assert first.json()["status"] == "approved"
    assert first.json()["decided_by"] == "bob"
    assert second.json() == first.json()


def test_the_opposite_decision_after_the_fact_is_a_conflict() -> None:
    client = _client(ExpenseStore.seeded())

    first = client.post(
        "/expenses/exp-1001/decision", json={"decision": "approve"}, headers=_bearer("bob-token")
    )
    second = client.post(
        "/expenses/exp-1001/decision", json={"decision": "reject"}, headers=_bearer("bob-token")
    )

    assert first.status_code == 200
    assert second.status_code == 409
    assert second.json()["error"]["code"] == "conflict"


def test_an_approver_cannot_reach_another_department() -> None:
    client = _client(ExpenseStore.seeded())

    response = client.post(
        "/expenses/exp-1003/decision",
        json={"decision": "reject"},
        headers=_bearer("bob-token"),
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "cross_department"


def test_an_unknown_expense_is_a_domain_error_the_shell_maps() -> None:
    client = _client(ExpenseStore.seeded())

    response = client.post(
        "/expenses/exp-9999/decision",
        json={"decision": "approve"},
        headers=_bearer("bob-token"),
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_a_zero_amount_is_refused_by_the_input_model() -> None:
    client = _client(ExpenseStore.seeded())

    response = client.post(
        "/expenses", json=_new_expense(amount="0.00"), headers=_bearer("alice-token")
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


# --- offboarding ------------------------------------------------------------


def test_the_hr_webhook_rejects_a_request_without_its_credential() -> None:
    store = ExpenseStore.seeded()
    client = _client(store)
    body = b'{"employee_id": "carol"}'

    unsigned = client.post("/webhooks/offboarding", content=body)
    wrong_key = client.post(
        "/webhooks/offboarding",
        content=body,
        headers={"X-Hub-Signature-256": _sign(body, secret="not-the-secret")},
    )

    assert unsigned.status_code == 401
    assert unsigned.json()["error"]["code"] == "unauthorized"
    assert wrong_key.status_code == 401
    # Nothing was offboarded: carol can still create an expense.
    assert (
        client.post("/expenses", json=_new_expense(), headers=_bearer("carol-token")).status_code
        == 201
    )


def test_an_offboarded_user_can_neither_create_nor_decide() -> None:
    client = _client(ExpenseStore.seeded())
    body = b'{"employee_id": "carol"}'

    accepted = client.post(
        "/webhooks/offboarding",
        content=body,
        headers={"X-Hub-Signature-256": _sign(body)},
    )
    created = client.post("/expenses", json=_new_expense(), headers=_bearer("carol-token"))
    decided = client.post(
        "/expenses/exp-1003/decision",
        json={"decision": "reject"},
        headers=_bearer("carol-token"),
    )

    assert accepted.status_code == 200
    assert accepted.json() == {"employee_id": "carol", "offboarded": True, "by": "hr-bridge"}
    assert created.status_code == 403
    assert created.json()["error"]["code"] == "offboarded"
    assert decided.status_code == 403
    assert decided.json()["error"]["code"] == "offboarded"


# --- web --------------------------------------------------------------------


def test_the_web_page_renders_an_expense_created_over_rest() -> None:
    client = _client(ExpenseStore.seeded())

    created = client.post(
        "/expenses",
        json=_new_expense(purpose="Airport taxi to the vendor site"),
        headers=_bearer("alice-token"),
    )
    assert created.status_code == 201

    page = client.get("/desk")

    assert page.status_code == 200
    assert "Airport taxi to the vendor site" in page.text
    assert "88.50" in page.text
    assert created.json()["id"] in page.text
    # The create form carries the CSRF echo the shell compares with its cookie.
    assert _CSRF_INPUT.search(page.text) is not None


def test_the_web_form_creates_an_expense_for_the_page_viewer() -> None:
    client = _client(ExpenseStore.seeded())

    page = client.get("/desk")
    match = _CSRF_INPUT.search(page.text)
    assert match is not None

    submitted = client.post(
        "/desk/expenses",
        data={
            "csrf_token": match.group(1),
            "amount": "23.40",
            "currency": "CNY",
            "purpose": "Desk lamp for the on-call room",
        },
    )

    assert submitted.status_code == 200

    refreshed = client.get("/desk")
    assert "Desk lamp for the on-call room" in refreshed.text


def test_the_web_form_without_the_csrf_echo_is_forbidden() -> None:
    client = _client(ExpenseStore.seeded())

    response = client.post(
        "/desk/expenses",
        data={"amount": "23.40", "currency": "CNY", "purpose": "no token"},
    )

    assert response.status_code == 403


# --- MCP --------------------------------------------------------------------


def test_mcp_bindings_are_declared_in_the_inventory() -> None:
    rows = ServiceDeskApp.application().inventory("mcp")

    assert [row["mcp"]["tool"] for row in rows] == [
        "expenses_create",
        "expenses_decide",
        "expenses_list",
    ]
    assert {row["surface"] for row in rows} == {"api"}
    assert all(row["id"] in {"expenses.list", "expenses.create", "expenses.decide"} for row in rows)


def test_mcp_tools_are_registered_with_their_input_schemas() -> None:
    pytest.importorskip(
        "mcp.server.mcpserver",
        reason="the MCP shell needs the [mcp] extra; the inventory assertion above still runs",
    )
    from mcp.server.mcpserver import MCPServer

    server = MCPServer("service-desk")
    ServiceDeskApp.application().mount_mcp(server)

    tools: dict[str, Any] = {
        name: server._tool_manager.get_tool(name)
        for name in ("expenses_list", "expenses_create", "expenses_decide")
    }
    assert all(tool is not None for tool in tools.values())

    list_tool = tools["expenses_list"]
    assert set(list_tool.parameters["properties"]) == {"status"}
    assert list_tool.annotations is not None
    assert list_tool.annotations.read_only_hint is True

    create_tool = tools["expenses_create"]
    assert set(create_tool.parameters["properties"]) == {"amount", "currency", "purpose"}
    assert create_tool.parameters["required"] == ["amount", "purpose"]

    decide_tool = tools["expenses_decide"]
    assert set(decide_tool.parameters["properties"]) == {"expense_id", "decision", "note"}
    assert decide_tool.parameters["required"] == ["expense_id", "decision"]
