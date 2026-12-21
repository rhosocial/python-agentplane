# src/rhosocial/agentplane/guard/rules.py

"""Static architecture checks for the Service-MVC-App contract.

These are test-time primitives, not runtime enforcement. They accept paths and
classes so the same checks work for the framework itself and for applications.
"""

from __future__ import annotations

import ast
import inspect
import re
import textwrap
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from ..actions import ActionSpec
from ..inputs import IDENTITY_ROLE_KEY, IDENTITY_ROLE_TARGET

_PROTOCOL_MODULES = ("fastapi", "flask", "mcp", "argparse", "sqlalchemy")
_FORBIDDEN_BRIDGES = ("to_thread", "run_in_executor", "asgiref", "anyio.to_thread")
#: The async track's own process entries. ``asyncio.run`` is legitimate there
#: (it drives an AsyncApplication's loop), and a bridge anywhere else.
_ASYNC_ENTRY_POINTS = (
    Path("shell/cli/async_.py"),
    Path("admin/async_.py"),
)


def assert_no_action_methods(package_root: Path) -> None:
    """Reject the removed ``action_<id>`` method convention."""
    for path in package_root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                if node.name.startswith("action_"):
                    raise AssertionError(
                        f"{path}:{node.lineno}: action_ methods are not allowed; "
                        "declare an ActionSpec with a standalone Action"
                    )


def assert_action_signature(*classes: type[Any]) -> None:
    """Actions expose exactly ``run(self, ctx)``."""
    for cls in classes:
        run = getattr(cls, "run", None)
        if run is None or not callable(run):
            raise AssertionError(f"{cls.__name__} has no callable run()")
        params = list(inspect.signature(run).parameters)
        if params != ["self", "ctx"]:
            raise AssertionError(f"{cls.__name__}.run must be (self, ctx), got {params}")


def assert_no_mutable_instance_state(*classes: type[Any]) -> None:
    """Action/Controller/Feature classes may inject in __init__, not mutate self later."""
    for cls in classes:
        source = textwrap.dedent(inspect.getsource(cls))
        tree = ast.parse(source)
        for fn in ast.walk(tree):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if fn.name == "__init__":
                continue
            for node in ast.walk(fn):
                if isinstance(node, ast.Assign):
                    for target in node.targets:
                        if (
                            isinstance(target, ast.Attribute)
                            and isinstance(target.value, ast.Name)
                            and target.value.id == "self"
                        ):
                            raise AssertionError(
                                f"{cls.__name__}.{fn.name} assigns to self.{target.attr}; "
                                "per-request state belongs in ActionContext"
                            )
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                    if node.func.id == "setattr" and node.args:
                        first = node.args[0]
                        if isinstance(first, ast.Name) and first.id == "self":
                            raise AssertionError(
                                f"{cls.__name__}.{fn.name} calls setattr(self, ...)"
                            )


def assert_surface_mandatory(*controllers: type[Any]) -> None:
    """``Controller.run`` / ``AsyncController.run`` must require a keyword-only surface."""
    for cls in controllers:
        signature = inspect.signature(cls.run)
        surface = signature.parameters.get("surface")
        if surface is None or surface.kind is not inspect.Parameter.KEYWORD_ONLY:
            raise AssertionError(f"{cls.__name__}.run must take a keyword-only surface")
        if surface.default is not inspect.Parameter.empty:
            raise AssertionError(f"{cls.__name__}.run must not default surface to None")


def assert_action_specs(actions: Iterable[ActionSpec]) -> None:
    """Cross-action invariants that ActionSpec cannot see alone."""
    seen_ids: set[str] = set()
    seen_rest: set[tuple[str, str]] = set()
    seen_cli: set[tuple[str, ...]] = set()
    seen_mcp: set[str] = set()
    for spec in actions:
        if spec.id in seen_ids:
            raise AssertionError(f"duplicate action id {spec.id!r}")
        seen_ids.add(spec.id)

        if spec.bounded and spec.output is None:
            raise AssertionError(f"bounded action {spec.id!r} must declare output")

        if spec.rest is not None and "rest" in spec.surfaces:
            key = (spec.rest.path, spec.rest.method)
            if key in seen_rest:
                raise AssertionError(f"duplicate REST route {key}")
            seen_rest.add(key)
        if spec.cli is not None and "cli" in spec.surfaces:
            if spec.cli.command in seen_cli:
                raise AssertionError(f"duplicate CLI command {spec.cli.command}")
            seen_cli.add(spec.cli.command)
        if spec.mcp is not None and "mcp" in spec.surfaces:
            if spec.mcp.tool in seen_mcp:
                raise AssertionError(f"duplicate MCP tool {spec.mcp.tool}")
            seen_mcp.add(spec.mcp.tool)


#: Identity-bearing words. A field is identity-bearing when the last meaningful
#: token is one of these, optionally followed by a qualifier (``user_id``), or
#: when it is an ownership qualifier followed by one (``target_user_id``).
_IDENTITY_BASES = frozenset(
    {"user", "tenant", "actor", "principal", "subject", "caller", "identity", "sub"}
)
_IDENTITY_QUALIFIERS = frozenset({"id", "uuid", "key", "name", "number", "no", "code"})
_IDENTITY_OWNERSHIP = frozenset(
    {
        "target",
        "managed",
        "administered",
        "admin",
        "object",
        "resource",
        "requested",
        "owner",
        "on",
        "for",
        "by",
        "changed",
        "edited",
        "created",
        "updated",
        "deleted",
        "assigned",
        "granted",
        "revoked",
        "approved",
        "author",
        "member",
    }
)
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_NAME_SEPARATOR = re.compile(r"[^A-Za-z0-9]+")


def _name_tokens(name: str) -> list[str]:
    spaced = _CAMEL_BOUNDARY.sub("_", name)
    return [token.lower() for token in _NAME_SEPARATOR.split(spaced) if token]


def _names_caller_identity(field: str) -> bool:
    """Whether *field* names an identity a caller could try to act as.

    Deliberately narrow: ``email_subject`` and ``user_agent`` are not identity
    fields, while ``user_id``, ``actor_user_id`` and ``target_principal`` are.
    """
    tokens = _name_tokens(field)
    if not tokens:
        return False
    if len(tokens) == 1:
        return tokens[0] in _IDENTITY_BASES
    if tokens[-1] in _IDENTITY_QUALIFIERS and tokens[-2] in _IDENTITY_BASES:
        return True
    return tokens[-1] in _IDENTITY_BASES and all(
        token in _IDENTITY_OWNERSHIP for token in tokens[:-1]
    )


def assert_identity_not_action_input(actions: Iterable[ActionSpec]) -> None:
    """C3: caller identity must never arrive as an Action input field.

    Identity is per-request state in ``ActionContext.identity``; accepting it as
    input would let a caller act as somebody else. Walking the typed input model
    of every registered action, a field such as ``user_id`` / ``tenant_id`` /
    ``actor`` / ``principal`` / ``subject`` / ``caller_id`` is refused.

    One exception is legitimate: an action that administers an identity (the
    console changing user X) may name its *target*. It must declare that,
    per field, in the model itself -- ``FieldSpec(..., identity="target")`` for
    mapping models, or a property carrying
    ``{"x-agentplane-identity-role": "target"}`` (Pydantic:
    ``Field(json_schema_extra=...)``). An action-level allowlist is deliberately
    not offered: an unmarked ``actor`` beside a marked ``user_id`` still fails.
    """
    for spec in actions:
        if spec.input is None:
            continue
        schema = spec.input.protocol_schema()
        properties = schema.get("properties", {})
        if not isinstance(properties, Mapping):
            raise AssertionError(f"action {spec.id!r}: input schema properties is not a mapping")
        for name, prop in properties.items():
            if not _names_caller_identity(name):
                continue
            marker = prop.get(IDENTITY_ROLE_KEY) if isinstance(prop, Mapping) else None
            if marker == IDENTITY_ROLE_TARGET:
                continue
            raise AssertionError(
                f"action {spec.id!r} declares identity field {name!r} as input; "
                "identity comes from ActionContext.identity, and an administered "
                f"target must be marked {IDENTITY_ROLE_KEY!r}: {IDENTITY_ROLE_TARGET!r}"
            )


def assert_typed_action_io(actions: Iterable[ActionSpec]) -> None:
    """Every declared input is a real model, not a loose mapping.

    The project rule is "fat model, thin controller": caller data is validated
    by an ``InputModel`` (``from_protocol_data`` + ``protocol_schema``), and the
    action receives the validated object.
    """
    for spec in actions:
        if spec.input is None:
            continue
        model = spec.input
        for name in ("from_protocol_data", "protocol_schema"):
            if not callable(getattr(model, name, None)):
                raise AssertionError(
                    f"action {spec.id!r} input {model!r} does not implement {name}()"
                )
        schema = model.protocol_schema()
        if not isinstance(schema, dict) or schema.get("type") != "object":
            raise AssertionError(f"action {spec.id!r} input schema must be a JSON object schema")


def assert_validation_lives_in_models(package_root: Path) -> None:
    """Protocol parsing is declared by models, never by half a model.

    A class that parses protocol data must also publish its schema -- that pair
    is what makes it an ``InputModel``. A stray ``from_protocol_data`` on a
    controller or shell is where validation starts leaking into execution code.
    """
    for path in package_root.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            methods = {
                item.name
                for item in node.body
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
            if "from_protocol_data" in methods and "protocol_schema" not in methods:
                raise AssertionError(
                    f"{path}:{node.lineno}: {node.name} parses protocol data without "
                    "declaring protocol_schema(); validation belongs to an InputModel"
                )


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def assert_track_isolation(package_root: Path) -> None:
    """Sync/async pairs (and Flask/FastAPI, CLI/async) must not import each other."""
    for path in package_root.rglob("sync.py"):
        modules = _imported_modules(path)
        if any("async_" in name for name in modules):
            raise AssertionError(f"{path}: sync module imports async track: {modules}")

    for path in package_root.rglob("async_.py"):
        modules = _imported_modules(path)
        if any(name.endswith("sync") or ".sync" in name for name in modules):
            raise AssertionError(f"{path}: async module imports sync track: {modules}")

    flask_modules = _imported_modules(package_root / "shell/rest/flask.py")
    if any("fastapi" in name or "starlette" in name for name in flask_modules):
        raise AssertionError(f"Flask REST shell imports FastAPI/Starlette: {flask_modules}")

    fastapi_modules = _imported_modules(package_root / "shell/rest/fastapi.py")
    if any("flask" in name for name in fastapi_modules):
        raise AssertionError(f"FastAPI REST shell imports Flask: {fastapi_modules}")

    sync_features = package_root / "features/sync"
    async_features = package_root / "features/async_"
    for path in sync_features.rglob("*.py"):
        modules = _imported_modules(path)
        if any("features.async_" in name for name in modules):
            raise AssertionError(f"{path}: sync feature imports async feature: {modules}")
    for path in async_features.rglob("*.py"):
        modules = _imported_modules(path)
        if any("features.sync" in name for name in modules):
            raise AssertionError(f"{path}: async feature imports sync feature: {modules}")


#: Directories that hold environments, caches or build output rather than source.
_IGNORED_DIRECTORIES = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "__pycache__",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        "build",
        "dist",
        "env",
        "node_modules",
        "site-packages",
        "venv",
        "virtualenv",
    }
)
_IGNORED_GENERATED_DIRECTORIES = frozenset({"generated", "_generated"})
_GENERATED_SUFFIXES = ("_pb2.py", "_pb2_grpc.py", "_generated.py", ".generated.py", "_gen.py")


def _is_ignored_directory(name: str) -> bool:
    return (
        name in _IGNORED_DIRECTORIES
        or name in _IGNORED_GENERATED_DIRECTORIES
        or name.startswith(".venv")
        or name.endswith(".egg-info")
    )


def _is_generated_file(name: str) -> bool:
    return any(name.lower().endswith(suffix) for suffix in _GENERATED_SUFFIXES)


def _source_files(package_root: Path) -> list[Path]:
    """Python sources under *package_root*, minus environments/build/generated."""
    files: list[Path] = []
    for path in sorted(package_root.rglob("*.py")):
        relative = path.relative_to(package_root)
        if any(_is_ignored_directory(part) for part in relative.parts[:-1]):
            continue
        if _is_generated_file(path.name):
            continue
        files.append(path)
    return files


def _module_name(path: Path, package_root: Path) -> str:
    parts = list(path.relative_to(package_root).with_suffix("").parts)
    if parts and parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _package_within(module: str, packages: Iterable[str]) -> str | None:
    for package in packages:
        if package and (module == package or module.startswith(package + ".")):
            return package
    return None


def _resolved_imports(path: Path, module: str) -> list[tuple[str, int]]:
    """Every module *path* imports, with relative imports resolved.

    ``from x import y`` yields both ``x`` and ``x.y``: ``y`` may be a submodule
    of a provider even when ``x`` alone is not a provider.
    """
    tree = ast.parse(path.read_text(encoding="utf-8"))
    package_parts = module.split(".") if path.name == "__init__.py" else module.split(".")[:-1]
    imported: list[tuple[str, int]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                imported.append((alias.name, node.lineno))
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                drop = node.level - 1
                if drop > len(package_parts):
                    base_parts: list[str] = []
                else:
                    base_parts = (
                        package_parts[: len(package_parts) - drop] if drop else list(package_parts)
                    )
                root = ".".join(part for part in (".".join(base_parts), node.module or "") if part)
            else:
                root = node.module or ""
            if root:
                imported.append((root, node.lineno))
            for alias in node.names:
                if alias.name == "*":
                    continue
                imported.append((f"{root}.{alias.name}" if root else alias.name, node.lineno))
    return imported


def assert_domain_packages_do_not_import_providers(
    package_root: Path,
    *,
    domain_packages: Iterable[str],
    provider_packages: Iterable[str],
) -> None:
    """C10/P2: a domain package must not import a provider package.

    Builds a static import graph (AST) over *package_root* and fails when any
    module inside a *domain_packages* entry imports a module inside a
    *provider_packages* entry, absolute or relative-resolved.

    Both sets are injected: the framework hard-codes no provider. **In-process
    library dependencies are not providers.** A domain application importing
    ``rhosocial.activerecord``, the ``webui`` frontend library or the ``user``
    identity library is ordinary library use; a provider is what the caller
    says it is (an external service SDK, a vendor client, another deployable),
    and only the caller knows which. Virtual environments, build output,
    caches and generated files are ignored.
    """
    domains = tuple(name for name in domain_packages if name)
    providers = tuple(name for name in provider_packages if name)
    if not domains or not providers:
        return
    for path in _source_files(package_root):
        module = _module_name(path, package_root)
        domain = _package_within(module, domains)
        if domain is None:
            continue
        for target, lineno in _resolved_imports(path, module):
            provider = _package_within(target, providers)
            if provider is None:
                continue
            relative = path.relative_to(package_root)
            raise AssertionError(
                f"{relative}:{lineno}: domain package {domain!r} imports provider "
                f"package {provider!r} ({target!r})"
            )


def assert_no_bridges(package_root: Path) -> None:
    """No cross-track runtime bridges; asyncio.run is allowed only as an async entry."""
    allowed = tuple(package_root / relative for relative in _ASYNC_ENTRY_POINTS)
    for path in package_root.rglob("*.py"):
        if "guard" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        for token in _FORBIDDEN_BRIDGES:
            if token in text:
                raise AssertionError(f"{path}: forbidden cross-track bridge {token!r}")
        if path not in allowed and "asyncio.run" in text:
            raise AssertionError(f"{path}: asyncio.run is only allowed in {allowed}")


def assert_environment_is_quarantined(package_root: Path) -> None:
    """Only the deploy adapters may read the process environment."""
    allowed = package_root / "deploy"
    for path in package_root.rglob("*.py"):
        if allowed in path.parents or "guard" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        for token in ("os.environ", "os.getenv", "getenv("):
            if token in text:
                raise AssertionError(
                    f"{path}: reads the environment ({token!r}); "
                    "take the values as a provider instead"
                )


def assert_core_is_protocol_free(package_root: Path) -> None:
    """Neutral modules must not import protocol kernels."""
    neutral = [
        package_root / "actions.py",
        package_root / "context.py",
        package_root / "views.py",
        package_root / "inputs.py",
        package_root / "errors.py",
        package_root / "features/base.py",
        package_root / "security/base.py",
        package_root / "surfaces/base.py",
        package_root / "application/base.py",
        package_root / "action",
        package_root / "controller",
        package_root / "core",
    ]
    files: list[Path] = []
    for item in neutral:
        if item.is_dir():
            files.extend(item.rglob("*.py"))
        elif item.is_file():
            files.append(item)
    for path in files:
        modules = _imported_modules(path)
        for name in modules:
            if any(name == proto or name.startswith(proto + ".") for proto in _PROTOCOL_MODULES):
                raise AssertionError(f"{path}: neutral module imports {name!r}")


# Re-exported for ``assert_action_specs(application.actions)`` convenience.
def specs_of(application: Any) -> list[ActionSpec]:
    return [mounted.spec for mounted in application.actions]
