# tests/unit/test_assist_serialization.py
"""The assist contract's JSON discipline and its dependency freedom."""

from __future__ import annotations

import ast
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from rhosocial.agentplane.assist import (
    AssistantEvent,
    AssistantReply,
    ChangeCard,
    CommandSpec,
    CompletionRequest,
    CompletionResult,
    ContextPlan,
    ContextSegment,
    ContextUsage,
    Message,
    MessagePart,
    PartKind,
    Session,
    ToolBudget,
    ToolCall,
    ToolCallDisplay,
    ToolOutcome,
    ToolSpec,
    TurnUsage,
    UsageReport,
)
from rhosocial.agentplane.assist.serialization import JsonShape

from .assist_samples import (
    json_round_trip,
    sample_command_spec,
    sample_completion_request,
    sample_completion_result,
    sample_events,
    sample_messages,
    sample_parts,
    sample_plan,
    sample_session,
    sample_tool_budget,
    sample_tool_spec,
    sample_turn_usage,
    sample_usage,
)

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "src" / "rhosocial" / "agentplane" / "assist"


def _imported_roots(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    roots: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                continue  # relative: a module inside this package
            if node.module:
                roots.add(node.module.split(".")[0])
    return roots


def test_the_assist_package_imports_only_the_standard_library() -> None:
    modules = sorted(PACKAGE.rglob("*.py"))
    assert modules
    for path in modules:
        foreign = _imported_roots(path) - sys.stdlib_module_names
        assert not foreign, f"{path} imports {sorted(foreign)}"


def test_the_assist_package_imports_without_pydantic() -> None:
    code = """
import sys

blocked = {"pydantic", "fastapi", "flask", "mcp", "httpx"}

class Block:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in blocked:
            raise ImportError(f"assist imported {name}")
        return None

sys.meta_path.insert(0, Block())

import rhosocial.agentplane.assist as assist
assert assist.Message and assist.ToolRegistry and assist.ContextBudget
loaded = sorted(m for m in blocked if m in sys.modules)
assert not loaded, loaded
print("ok")
"""
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    result = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def _json_samples() -> list[tuple[str, dict[str, Any]]]:
    samples: list[tuple[str, dict[str, Any]]] = []
    for kind, part in sample_parts().items():
        samples.append((f"part:{kind.value}", part.to_json()))
    for kind, event in sample_events().items():
        samples.append((f"event:{kind.value}", event.to_json()))
    for index, message in enumerate(sample_messages()):
        samples.append((f"message:{index}", message.to_json()))
    samples.append(("session", sample_session().to_json()))
    samples.append(("context-usage", sample_usage().to_json()))
    samples.append(("turn-usage", sample_turn_usage().to_json()))
    samples.append(("context-plan", sample_plan().to_json()))
    samples.append(
        ("tool-call", ToolCall(call_id="c-1", name="outline", arguments={"x": 1}).to_json())
    )
    samples.append(("tool-outcome", ToolOutcome.ok("done", data={"n": 1}).to_json()))
    samples.append(("change-card", ChangeCard(label="edited", added=1).to_json()))
    samples.append(("tool-display", ToolCallDisplay(title="t", preview="p").to_json()))
    samples.append(("tool-spec", sample_tool_spec().to_json()))
    samples.append(("tool-budget", sample_tool_budget().to_json()))
    samples.append(("command-spec", sample_command_spec().to_json()))
    samples.append(("completion-request", sample_completion_request().to_json()))
    samples.append(("completion-result", sample_completion_result().to_json()))
    samples.append(("usage-report", UsageReport(input_tokens=3).to_json()))
    return samples


def _assert_native(value: object) -> None:
    if value is None or isinstance(value, (str, bool, int, float)):
        return
    if isinstance(value, dict):
        for key, item in value.items():
            assert isinstance(key, str)
            _assert_native(item)
        return
    if isinstance(value, list):
        for item in value:
            _assert_native(item)
        return
    raise AssertionError(f"not JSON-native: {type(value).__name__}")


@pytest.mark.parametrize(("name", "payload"), _json_samples())
def test_every_contract_emits_json_native_data(name: str, payload: dict[str, Any]) -> None:
    _assert_native(payload)
    assert payload["schema_version"] == 1
    assert json.loads(json.dumps(payload)) == payload


def test_from_json_rejects_an_unknown_schema_version() -> None:
    payload = sample_parts()[PartKind.TEXT].to_json()
    payload["schema_version"] = 2
    with pytest.raises(ValueError):
        MessagePart.from_json(payload)


def test_canonical_rendering_is_stable() -> None:
    part = sample_parts()[PartKind.TOOL_CALL]
    assert JsonShape.canonical(part) == JsonShape.canonical(part)
    assert JsonShape.canonical({"b": 1, "a": 2}) == JsonShape.canonical({"a": 2, "b": 1})


def test_contracts_round_trip_through_real_json_text() -> None:
    for value, decoder in (
        (sample_parts()[PartKind.TOOL_CALL], MessagePart.from_json),
        (sample_events()[next(iter(sample_events()))], AssistantEvent.from_json),
        (sample_messages()[0], Message.from_json),
        (sample_session(), Session.from_json),
        (sample_usage(), ContextUsage.from_json),
        (sample_turn_usage(), TurnUsage.from_json),
        (sample_plan(), ContextPlan.from_json),
        (sample_tool_spec(), ToolSpec.from_json),
        (sample_tool_budget(), ToolBudget.from_json),
        (sample_command_spec(), CommandSpec.from_json),
        (sample_completion_request(), CompletionRequest.from_json),
        (sample_completion_result(), CompletionResult.from_json),
        (AssistantReply(), AssistantReply.from_json),
        (ContextSegment(kind="k", source_id="s", tokens=1), ContextSegment.from_json),
    ):
        assert json_round_trip(value, decoder) == value
