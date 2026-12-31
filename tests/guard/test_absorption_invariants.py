# tests/guard/test_absorption_invariants.py
"""The packaging invariants the MCP absorption must not break.

Four claims, each of which is invisible at runtime until it is violated in a
deployment that installed fewer extras than the developer did:

1. the core imports without the ``[mcp]`` extra (no ``mcp`` / ``pyjwt`` /
   ``httpx`` / ``pydantic`` at import time);
2. the MCP shell reaches no persistence layer — the framework has none;
3. the extras and the empty core dependency list are the contract;
4. the absorbed public API keeps its names and the assembler its signature.
"""

from __future__ import annotations

import inspect
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "src" / "rhosocial" / "agentplane"

#: Modules that only the ``[mcp]`` extra (or an application's own dependency
#: list) may provide. The core must import with all of them unavailable.
_EXTRA_ONLY = ("mcp", "mcp_types", "jwt", "httpx", "httpx2", "pydantic", "starlette")


def _run(code: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    return subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        env=env,
        timeout=120,
    )


def test_the_core_imports_without_the_mcp_extra() -> None:
    """The claim that lets a REST- or CLI-only service install the framework.

    A meta-path hook refuses the extra's packages outright, so an import that
    merely *tries* fails loudly rather than silently pulling in the extra.
    """
    blocked = "{" + ", ".join(repr(name) for name in _EXTRA_ONLY) + "}"
    code = f"""
import sys

blocked = {blocked}

class _Block:
    def find_spec(self, name, path=None, target=None):
        if name.split(".")[0] in blocked:
            raise ImportError(f"importing {{name}} proves the core needs an extra")
        return None

sys.meta_path.insert(0, _Block())

import rhosocial.agentplane as core
assert core.Principal and core.ServiceConfig and core.ScopeSet
loaded = sorted(m for m in blocked if m in sys.modules)
assert not loaded, loaded
print("ok")
"""
    result = _run(code)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_the_mcp_shell_imports_without_a_persistence_layer() -> None:
    """There is no ORM in this framework, and the MCP shell must not grow one.

    The retired library's ``orm/`` package is deliberately not absorbed: it had
    no consumer anywhere in the organisation. This asserts both halves — the
    package does not exist, and importing the shell does not reach for one.
    """
    assert not (PACKAGE / "orm").exists(), "the framework has no persistence layer"

    referenced = [
        path
        for path in (PACKAGE / "shell" / "mcp").rglob("*.py")
        if "agentplane.orm" in path.read_text(encoding="utf-8")
        or "..orm" in path.read_text(encoding="utf-8")
        or "...orm" in path.read_text(encoding="utf-8")
    ]
    assert not referenced, f"MCP shell references an ORM module: {referenced}"

    code = """
import sys
import rhosocial.agentplane.shell.mcp as shell
assert shell.build_mcp_app
loaded = sorted(
    m for m in sys.modules if m == "rhosocial.agentplane.orm"
    or m.startswith("rhosocial.agentplane.orm.")
)
assert not loaded, loaded
print("ok")
"""
    result = _run(code)
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "ok"


def test_the_dependency_contract_is_unchanged() -> None:
    """Core stays dependency-free; the MCP extra stays exactly three packages."""
    import tomllib  # local: stdlib only from 3.11, and isort/ruff disagree on it

    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]

    assert project["dependencies"] == []
    extras = project["optional-dependencies"]
    assert extras["mcp"] == ["mcp>=2.3,<3", "pyjwt[crypto]>=2.10.1", "httpx>=0.27"]
    assert "orm" not in extras


def test_the_framework_carries_no_database_of_its_own() -> None:
    """The framework half ships no ORM; the task-space storage impl is the only seam.

    The split is deliberate: the framework is protocol- and database-neutral, so
    a deployment that only needs the shells never installs a driver. The
    task-space storage implementation under ``task_space_storage`` is the
    database-facing half of that feature, delivered as an optional extra.
    """
    storage = PACKAGE / "task_space_storage"
    offenders = [
        path
        for path in PACKAGE.rglob("*.py")
        if "rhosocial.activerecord" in path.read_text(encoding="utf-8")
        and storage not in path.parents
    ]
    assert not offenders, f"the framework reaches for an ORM: {offenders}"


def test_the_assembler_keeps_its_calling_shape() -> None:
    """A consumer migrating from the retired package changes imports only."""
    from rhosocial.agentplane.shell.mcp import build_mcp_app

    parameters = inspect.signature(build_mcp_app).parameters
    assert list(parameters) == [
        "server",
        "config",
        "verifier",
        "mcp_path",
        "json_response",
        "resolve_projection",
        "enforce_protocol_revision",
        "backchannel",
        "max_sessions",
        "session_idle_timeout",
        "kwargs",
    ]
    for name in (
        "json_response",
        "resolve_projection",
        "enforce_protocol_revision",
        "backchannel",
    ):
        assert parameters[name].kind is inspect.Parameter.KEYWORD_ONLY, name
    assert parameters["json_response"].default is False
    assert parameters["resolve_projection"].default is True
    assert parameters["enforce_protocol_revision"].default is False
    assert parameters["backchannel"].default is False


def test_the_absorbed_public_names_are_importable_from_both_facades() -> None:
    """One package, two documented entry points, the same objects."""
    import rhosocial.agentplane as top
    import rhosocial.agentplane.security as security
    import rhosocial.agentplane.shell.mcp as shell

    from_security = (
        "Principal",
        "SELF_ISSUED",
        "CredentialSource",
        "DiscoverySource",
        "ScopeSet",
        "ScopePolicy",
        "NO_SCOPE",
        "ServiceConfig",
        "OAuthConfig",
        "JwksCache",
        "AsyncJwksCache",
        "JwtTokenVerifier",
        "resolve_for_sdk",
        "current_principal",
        "set_current_principal",
        "PRM_PATH",
    )
    for name in from_security:
        assert hasattr(security, name), f"security lost {name}"

    for name in ("build_mcp_app", "auth_settings", "ResourceEndpoints"):
        assert hasattr(shell, name), f"shell.mcp lost {name}"
    for name in (
        "BACKCHANNEL_PROTOCOL_VERSION",
        "DEFAULT_MAX_SESSIONS",
        "DEFAULT_SESSION_IDLE_TIMEOUT",
        "PROTOCOL_REVISION",
    ):
        assert hasattr(shell, name), f"shell.mcp lost {name}"

    # The facade re-exports identity and configuration, and resolves the
    # MCP-dependent names lazily.
    for name in (
        "Principal",
        "SELF_ISSUED",
        "CredentialSource",
        "ScopeSet",
        "ServiceConfig",
        "current_principal",
        "JwksCache",
        "JwtTokenVerifier",
        "build_mcp_app",
        "auth_settings",
        "ResourceEndpoints",
        "BACKCHANNEL_PROTOCOL_VERSION",
    ):
        assert name in top.__all__ or hasattr(top, name), f"facade lost {name}"

    assert security.JwksCache is top.JwksCache
    assert security.Principal is top.Principal


def test_the_sync_track_has_no_mcp_twin() -> None:
    """MCP's transports and sessions are asyncio; there is deliberately no pair.

    A synchronous MCP app would be a second verification stack to keep in step
    with the algorithm allowlist, and nothing could run it.
    """
    shell_dir = PACKAGE / "shell" / "mcp"
    assert (shell_dir / "async_.py").is_file()
    assert not (shell_dir / "sync.py").exists()
    assert not (shell_dir / "sync").exists()
