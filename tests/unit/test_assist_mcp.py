# tests/unit/test_assist_mcp.py
"""MCP contracts: naming, server specs, the catalogue and its degradation.

The SDK-based client is checked only where it needs no server: its
configuration surface, and the fact that the SDK is imported lazily. No test
starts a real MCP server or touches the network.
"""

from __future__ import annotations

import ast
import json
import os
from pathlib import Path

import pytest

from rhosocial.agentplane import ValidationError
from rhosocial.agentplane.assist import (
    McpCatalog,
    McpDiscoveryPort,
    McpServerSpec,
    McpToolDeclaration,
    McpToolName,
    McpTransport,
    ToolSpec,
)
from rhosocial.agentplane.extras.mcp import SdkMcpDiscovery

SRC = Path(__file__).resolve().parents[2] / "src" / "rhosocial" / "agentplane"


class FakeDiscoveryPort:
    """Answers per server name; an Exception answer stands for a broken server."""

    def __init__(self, answers: dict[str, tuple[McpToolDeclaration, ...] | Exception]) -> None:
        self.answers = dict(answers)
        self.calls: list[str] = []

    async def list_tools(self, server: McpServerSpec) -> tuple[McpToolDeclaration, ...]:
        self.calls.append(server.name)
        answer = self.answers[server.name]
        if isinstance(answer, Exception):
            raise answer
        return answer


def make_stdio_server(**overrides) -> McpServerSpec:
    values: dict = {
        "name": "github",
        "transport": McpTransport.STDIO,
        "command": "npx",
        "args": ("-y", "server-github"),
        "env_names": frozenset({"GITHUB_TOKEN"}),
    }
    values.update(overrides)
    return McpServerSpec(**values)


def make_http_server(**overrides) -> McpServerSpec:
    values: dict = {
        "name": "jira",
        "transport": McpTransport.STREAMABLE_HTTP,
        "url": "https://mcp.example.com/jira",
        "authorization_env": "JIRA_TOKEN",
    }
    values.update(overrides)
    return McpServerSpec(**values)


def json_round_trip(value, decoder):
    return decoder(json.loads(json.dumps(value.to_json())))


def test_fake_port_satisfies_the_discovery_protocol() -> None:
    assert isinstance(FakeDiscoveryPort({}), McpDiscoveryPort)


def resolved_module(path: Path, node: ast.ImportFrom) -> str:
    """The dotted module an ImportFrom resolves to, relative imports included."""
    module = node.module or ""
    if node.level == 0:
        return module
    package = path.relative_to(SRC).with_suffix("").parts[:-1]
    keep = len(package) - (node.level - 1)
    if keep < 0:
        return module
    return ".".join(package[:keep] + tuple(module.split(".")))


def test_transport_values_are_pinned() -> None:
    assert [transport.value for transport in McpTransport] == [
        "stdio",
        "streamable_http",
        "sse",
    ]
    assert not McpTransport.STDIO.is_http
    assert McpTransport.STREAMABLE_HTTP.is_http
    assert McpTransport.SSE.is_http


@pytest.mark.parametrize(
    "overrides",
    [
        {"command": None},
        {"url": "https://mcp.example.com/github"},
        {"transport": McpTransport.STREAMABLE_HTTP, "command": None},
        {"transport": McpTransport.STREAMABLE_HTTP, "url": "https://mcp.example.com/jira"},
        {
            "transport": McpTransport.STREAMABLE_HTTP,
            "command": None,
            "url": "https://mcp.example.com/jira",
            "env_names": frozenset({"TOKEN"}),
        },
        {
            "transport": McpTransport.SSE,
            "command": None,
            "url": "https://mcp.example.com/sse",
            "args": ("extra",),
        },
        {"env_names": frozenset({"TOKEN=secret"})},
        {"authorization_env": "TOKEN=secret"},
        {"name": "not allowed"},
        {
            "transport": McpTransport.STREAMABLE_HTTP,
            "command": None,
            "url": "https://user:secret@mcp.example.com/jira",
        },
        {
            "transport": McpTransport.STREAMABLE_HTTP,
            "command": None,
            "url": "ftp://mcp.example.com/jira",
        },
    ],
)
def test_server_spec_rejects_invalid_shapes(overrides) -> None:
    with pytest.raises(ValidationError):
        make_stdio_server(**overrides)


def test_server_spec_accepts_stdio_and_http() -> None:
    stdio = make_stdio_server()
    assert stdio.transport is McpTransport.STDIO
    assert stdio.command == "npx"
    assert stdio.env_names == frozenset({"GITHUB_TOKEN"})
    http = make_http_server()
    assert http.transport.is_http
    assert http.command is None
    assert http.url == "https://mcp.example.com/jira"


@pytest.mark.parametrize(
    ("value", "decoder"),
    [
        (make_stdio_server(), McpServerSpec.from_json),
        (make_http_server(), McpServerSpec.from_json),
        (McpToolName.of("github", "list issues"), McpToolName.from_json),
        (
            McpToolDeclaration(
                server="github",
                name="list_issues",
                description="List issues",
                input_schema={"type": "object", "properties": {"limit": {"type": "integer"}}},
                required_scope="github.issues:read",
            ),
            McpToolDeclaration.from_json,
        ),
        (
            McpCatalog(
                tools=(McpToolDeclaration(server="github", name="list_issues"),),
                failures={"jira": "timeout after 30s"},
            ),
            McpCatalog.from_json,
        ),
    ],
)
def test_contracts_round_trip(value, decoder) -> None:
    assert json_round_trip(value, decoder) == value


@pytest.mark.parametrize(
    ("value", "decoder"),
    [
        (make_stdio_server(), McpServerSpec.from_json),
        (make_http_server(), McpServerSpec.from_json),
        (McpToolName.of("github", "list_issues"), McpToolName.from_json),
        (McpToolDeclaration(server="github", name="list_issues"), McpToolDeclaration.from_json),
        (McpCatalog(failures={"jira": "boom"}), McpCatalog.from_json),
    ],
)
def test_contracts_reject_unknown_fields(value, decoder) -> None:
    payload = value.to_json()
    payload["unexpected"] = 1
    with pytest.raises(ValueError):
        decoder(payload)


def test_tool_name_prefixes_the_server() -> None:
    assert McpToolName.of("github", "list_issues").value == "github__list_issues"


def test_tool_name_sanitises_to_the_safe_alphabet() -> None:
    assert McpToolName.of("git hub", "list.issues").value == "git_hub__list_issues"


def test_tool_name_resolves_collisions_deterministically() -> None:
    existing = frozenset({"github__list_issues"})
    assert (
        McpToolName.of("github", "list_issues", existing=existing).value == "github__list_issues_2"
    )
    taken = existing | {"github__list_issues_2"}
    assert McpToolName.of("github", "list_issues", existing=taken).value == "github__list_issues_3"


def test_tool_name_is_bounded_with_a_digest() -> None:
    server, tool = "s" * 60, "t" * 60
    name = McpToolName.of(server, tool)
    assert len(name.value) == 64
    assert name.value == McpToolName.of(server, tool).value
    assert McpToolName.of(server, tool + "x").value != name.value


def test_tool_name_suffix_keeps_the_budget() -> None:
    server, tool = "s" * 60, "t" * 60
    first = McpToolName.of(server, tool)
    second = McpToolName.of(server, tool, existing=frozenset({first.value}))
    third = McpToolName.of(server, tool, existing=frozenset({first.value, second.value}))
    assert len(second.value) == 64
    assert second.value.endswith("_2")
    assert third.value.endswith("_3")


@pytest.mark.parametrize("value", ["", "has space", "x" * 65, "dot.name"])
def test_tool_name_rejects_unsafe_values(value) -> None:
    with pytest.raises(ValidationError):
        McpToolName(value)


@pytest.mark.parametrize(
    "overrides",
    [
        {"server": "bad name"},
        {"name": ""},
        {"name": "x" * 129},
        {"name": "line\nbreak"},
        {"required_scope": ""},
    ],
)
def test_tool_declaration_rejects_invalid_shapes(overrides) -> None:
    values: dict = {"server": "github", "name": "list_issues"}
    values.update(overrides)
    with pytest.raises(ValidationError):
        McpToolDeclaration(**values)


def test_tool_declaration_requires_json_native_schema() -> None:
    with pytest.raises(TypeError):
        McpToolDeclaration(server="github", name="x", input_schema={"bad": object()})


async def test_catalog_degrades_per_server() -> None:
    tool = McpToolDeclaration(
        server="github",
        name="list_issues",
        description="List issues",
        input_schema={"type": "object"},
        required_scope="github.issues:read",
    )
    port = FakeDiscoveryPort(
        {
            "github": (tool,),
            "jira": RuntimeError(
                "cannot reach https://alice:hunter2@mcp.example.com/rpc?access_token=tok-123"
            ),
        }
    )
    catalog = await McpCatalog.of([make_stdio_server(), make_http_server()], port)
    assert [declaration.name for declaration in catalog.tools] == ["list_issues"]
    assert set(catalog.failures) == {"jira"}
    summary = catalog.failure("jira") or ""
    assert "hunter2" not in summary
    assert "tok-123" not in summary
    assert "mcp.example.com" in summary
    assert "\n" not in summary
    assert len(summary) <= 200
    assert port.calls == ["github", "jira"]
    assert catalog.failure("github") is None


async def test_catalog_skips_disabled_servers() -> None:
    port = FakeDiscoveryPort({"github": ()})
    catalog = await McpCatalog.of([make_stdio_server(enabled=False)], port)
    assert catalog.tools == ()
    assert catalog.failures == {}
    assert port.calls == []


async def test_catalog_applies_the_server_whitelist() -> None:
    tools = (
        McpToolDeclaration(server="github", name="list_issues"),
        McpToolDeclaration(server="github", name="create_issue"),
    )
    port = FakeDiscoveryPort({"github": tools})
    catalog = await McpCatalog.of(
        [make_stdio_server(allowed_tools=frozenset({"create_issue"}))], port
    )
    assert [declaration.name for declaration in catalog.tools] == ["create_issue"]


async def test_catalog_rejects_duplicate_server_names() -> None:
    port = FakeDiscoveryPort({"github": ()})
    with pytest.raises(ValidationError):
        await McpCatalog.of([make_stdio_server(), make_stdio_server()], port)


async def test_catalog_requires_a_discovery_port() -> None:
    with pytest.raises(ValidationError):
        await McpCatalog.of([], object())


async def test_catalog_records_a_port_answering_for_another_server() -> None:
    port = FakeDiscoveryPort({"github": (McpToolDeclaration(server="jira", name="x"),)})
    catalog = await McpCatalog.of([make_stdio_server()], port)
    assert catalog.tools == ()
    assert "github" in catalog.failures


def test_catalog_maps_declarations_to_tool_specs() -> None:
    declaration = McpToolDeclaration(
        server="github",
        name="list issues",
        input_schema={"type": "object", "properties": {}},
        required_scope="github.issues:read",
    )
    specs = McpCatalog(tools=(declaration,)).to_tool_specs()
    assert len(specs) == 1
    assert isinstance(specs[0], ToolSpec)
    assert specs[0].name == "github__list_issues"
    assert specs[0].required_scope == "github.issues:read"
    assert specs[0].description


def test_catalog_tool_spec_names_resolve_collisions_deterministically() -> None:
    catalog = McpCatalog(
        tools=(
            McpToolDeclaration(server="a", name="b__c"),
            McpToolDeclaration(server="a__b", name="c"),
        )
    )
    names = [spec.name for spec in catalog.to_tool_specs()]
    assert names == ["a__b__c", "a__b__c_2"]
    assert names == [spec.name for spec in catalog.to_tool_specs()]


def test_failure_summary_scrubs_credentials() -> None:
    summary = McpCatalog.summarize(
        RuntimeError(
            "POST https://alice:hunter2@mcp.example.com/rpc?token=abc123 "
            "failed with Authorization: Bearer eyJhbGciOi"
        )
    )
    assert "hunter2" not in summary
    assert "abc123" not in summary
    assert "eyJhbGciOi" not in summary
    assert "mcp.example.com" in summary


def test_failure_summary_is_single_line_and_bounded() -> None:
    summary = McpCatalog.summarize(RuntimeError("first line\nsecond line " + "x" * 500))
    assert "\n" not in summary
    assert len(summary) <= 200


def test_catalog_normalises_failure_data() -> None:
    catalog = McpCatalog(failures={"jira": "boom\nhttps://alice:hunter2@host/x"})
    summary = catalog.failures["jira"]
    assert "\n" not in summary
    assert "hunter2" not in summary


def test_sdk_discovery_rejects_a_non_positive_timeout() -> None:
    with pytest.raises(ValidationError):
        SdkMcpDiscovery(timeout_seconds=0)


def test_sdk_discovery_forwards_only_named_environment(monkeypatch) -> None:
    monkeypatch.setenv("MCP_TEST_TOKEN", "value")
    server = make_stdio_server(
        env_names=frozenset({"MCP_TEST_TOKEN", "MCP_TEST_ABSENT"}),
        authorization_env=None,
    )
    assert SdkMcpDiscovery(environment=os.environ).environment(server) == {
        "MCP_TEST_TOKEN": "value"
    }


def test_sdk_discovery_builds_the_authorization_header(monkeypatch) -> None:
    monkeypatch.setenv("MCP_TEST_AUTH", "abc")
    headers = SdkMcpDiscovery(environment=os.environ).headers(
        make_http_server(authorization_env="MCP_TEST_AUTH")
    )
    assert headers == {"Authorization": "Bearer abc"}


def test_sdk_discovery_keeps_a_complete_authorization_value(monkeypatch) -> None:
    monkeypatch.setenv("MCP_TEST_AUTH", "Basic dXNlcjpwdw==")
    headers = SdkMcpDiscovery(environment=os.environ).headers(
        make_http_server(authorization_env="MCP_TEST_AUTH")
    )
    assert headers == {"Authorization": "Basic dXNlcjpwdw=="}


async def test_sdk_discovery_refuses_a_disabled_server() -> None:
    with pytest.raises(ValidationError):
        await SdkMcpDiscovery().list_tools(make_stdio_server(enabled=False))


def test_assist_never_imports_the_mcp_sdk() -> None:
    modules = sorted((SRC / "assist").rglob("*.py"))
    assert modules
    for path in modules:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] != "mcp", (path, alias.name)
                    assert not alias.name.startswith("rhosocial.agentplane.extras"), path
            elif isinstance(node, ast.ImportFrom):
                target = resolved_module(path, node)
                assert target.split(".")[0] != "mcp", (path, target)
                assert not target.startswith("rhosocial.agentplane.extras"), (path, target)


def test_extras_imports_the_mcp_sdk_lazily() -> None:
    tree = ast.parse((SRC / "extras" / "mcp.py").read_text(encoding="utf-8"))
    top_level = [node for node in tree.body if isinstance(node, (ast.Import, ast.ImportFrom))]
    roots: list[str] = []
    for node in top_level:
        if isinstance(node, ast.Import):
            roots.extend(alias.name.split(".")[0] for alias in node.names)
        elif node.level == 0 and node.module:
            roots.append(node.module.split(".")[0])
    assert "mcp" not in roots
    assert "httpx2" not in roots
