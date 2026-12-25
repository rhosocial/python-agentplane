# tests/test_configuration_shape.py
"""Deployment values are configuration by SHAPE, not by value.

Three structural invariants (see deploy/CONFIGURATION-POLICY.md):

1. One reader: `os.environ` / `os.getenv` appears only in the modules that own
   configuration (settings / config / serve).
2. No default outside settings: a parameter that carries a deployment value
   (cookie, issuer, audience, resource, login/public URL, domain, bind
   host/port, schema, secret, certificate path) may not have a default unless
   it is declared in a settings module.
3. Names are owned by the platform: an environment name is written as
   `<BRAND>_<APP>_<FIELD>`, where `<BRAND>` is read once from `APP_BRAND`
   (default `RHOSOCIAL`) and every other name is composed from it. A literal
   name in a settings module therefore either starts with the default brand or
   is the brand bootstrap variable itself; the pre-brand `CONSOLE_*` form is
   read through the brand, not written down.

All three are independent of the literal, so a future hardcoded value fails the
guard wherever it appears, whatever it says.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"

if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

#: Modules allowed to read the environment (rule 1).
ENV_READERS = ("config", "settings", "serve", "cli")

#: Rule 5: the one bootstrap variable naming the deployment's brand.
BRAND_VARIABLE = "APP_BRAND"

#: Rule 5: the brand a deployment gets when it names none.
DEFAULT_BRAND = "RHOSOCIAL"

#: Rule 5: this application's segment.
APP_SEGMENT = "CONSOLE"

#: Parameter names that carry a deployment value (rule 2).
VALUE_NAME_PARTS = (
    "cookie",
    "issuer",
    "audience",
    "resource",
    "jwks",
    "login_url",
    "public_url",
    "domain",
    "bind_host",
    "bind_port",
    "schema",
    "secret",
    "cert",
    "samesite",
)


class EnvironmentName:
    """One literal environment name, with the module and line it came from."""

    def __init__(self, module: Path, value: str, line: int) -> None:
        self.module = module
        self.value = value
        self.line = line

    @property
    def is_owned_by_the_platform(self) -> bool:
        """Whether the brand segment is the platform's, per rule 5."""
        if self.value == BRAND_VARIABLE:
            return True
        return self.value.startswith(f"{DEFAULT_BRAND}_")


class Module:
    def __init__(self, path: Path, text: str | None = None) -> None:
        self.path = path
        self.text = path.read_text(encoding="utf-8-sig") if text is None else text
        self.tree = ast.parse(self.text)

    @property
    def is_env_reader(self) -> bool:
        return self.path.stem.startswith(ENV_READERS)

    def environment_reads(self) -> list[int]:
        accesses: list[int] = []
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Attribute) and node.attr in ("environ", "getenv"):
                if isinstance(node.value, ast.Name) and node.value.id == "os":
                    accesses.append(node.lineno)
            elif isinstance(node, ast.Name) and node.id == "environ":
                accesses.append(node.lineno)
        return accesses

    def environment_names(self) -> list[EnvironmentName]:
        """Every string literal handed to the environment, with its line."""
        names: list[EnvironmentName] = []
        for node in ast.walk(self.tree):
            literal = self._environment_name_of(node)
            if literal is not None:
                names.append(EnvironmentName(self.path, literal.value, literal.lineno))
        return names

    def defines(self, value: str) -> bool:
        """Whether a string constant with exactly *value* is assigned here."""
        for node in ast.walk(self.tree):
            if not isinstance(node, (ast.Assign, ast.AnnAssign)):
                continue
            target = node.value
            if isinstance(target, ast.Constant) and target.value == value:
                return True
        return False

    def defaulted_deployment_parameters(self) -> list[tuple[str, int]]:
        found: list[tuple[str, int]] = []
        for node in ast.walk(self.tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            arguments = node.args
            positional = list(arguments.posonlyargs) + list(arguments.args)
            defaults = [None] * (len(positional) - len(arguments.defaults))
            defaults += list(arguments.defaults)
            for parameter, default in zip(positional, defaults, strict=True):
                if self._carries_a_value(default) and self._is_deployment_value(parameter.arg):
                    found.append((parameter.arg, parameter.lineno))
            for parameter, default in zip(arguments.kwonlyargs, arguments.kw_defaults, strict=True):
                if self._carries_a_value(default) and self._is_deployment_value(parameter.arg):
                    found.append((parameter.arg, parameter.lineno))
        return found

    @staticmethod
    def _environment_name_of(node: ast.AST) -> ast.Constant | None:
        """The literal name in `os.getenv(..)` / `os.environ.get(..)` / `os.environ[..]`."""
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            owner = node.func.value
            reads_environment = node.func.attr == "getenv" or (
                node.func.attr == "get"
                and isinstance(owner, ast.Attribute)
                and owner.attr == "environ"
            )
            if reads_environment and node.args:
                return Module._a_string(node.args[0])
            return None
        if isinstance(node, ast.Subscript):
            owner = node.value
            if isinstance(owner, ast.Attribute) and owner.attr == "environ":
                return Module._a_string(node.slice)
        return None

    @staticmethod
    def _a_string(node: ast.AST) -> ast.Constant | None:
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            return node
        return None

    @staticmethod
    def _carries_a_value(default) -> bool:
        """A default counts when it is a real value, not "unset"."""
        if isinstance(default, ast.Constant):
            return default.value not in (None, "", Ellipsis)
        return default is not None

    @staticmethod
    def _is_deployment_value(name: str) -> bool:
        return any(part in name for part in VALUE_NAME_PARTS)


class SourceScan:
    def __init__(self, path: Path = SRC) -> None:
        self._path = path

    def modules(self) -> list[Module]:
        return [
            Module(item) for item in self._path.rglob("*.py") if "__pycache__" not in item.parts
        ]


class TestConfigurationShape:
    def test_only_a_settings_module_reads_the_environment(self) -> None:
        offenders = [
            (module.path, module.environment_reads())
            for module in SourceScan().modules()
            if not module.is_env_reader and module.environment_reads()
        ]

        assert offenders == [], f"environment read outside a settings module: {offenders}"

    def test_no_deployment_parameter_has_a_default_outside_settings(self) -> None:
        offenders = [
            (module.path, name, line)
            for module in SourceScan().modules()
            if not module.is_env_reader
            for name, line in module.defaulted_deployment_parameters()
        ]

        assert offenders == [], f"defaulted deployment parameter: {offenders}"


class TestEnvironmentNames:
    """Rule 5: `<BRAND>_<APP>_<FIELD>`, composed, never compiled in."""

    def test_every_environment_name_carries_the_brand(self) -> None:
        offenders = [
            (name.module, name.value, name.line)
            for module in SourceScan().modules()
            for name in module.environment_names()
            if not name.is_owned_by_the_platform
        ]

        assert offenders == [], f"environment name without the brand: {offenders}"

    def test_the_settings_module_bootstraps_the_brand(self) -> None:
        settings = Module(
            SRC / "rhosocial" / "agentplane_console" / "settings.py",
        )

        assert settings.defines(BRAND_VARIABLE), (
            "the settings module must carry the one bootstrap variable "
            f"{BRAND_VARIABLE} every other name is composed from"
        )

    def test_a_pre_brand_literal_is_refused(self) -> None:
        """The check itself: an old-style literal cannot pass rule 5."""
        module = Module(
            Path("settings.py"),
            'import os\n\n\ndef read():\n    return os.getenv("CONSOLE_ISSUER", "")\n',
        )

        names = module.environment_names()

        assert [(name.value, name.line) for name in names] == [("CONSOLE_ISSUER", 5)]
        assert not names[0].is_owned_by_the_platform

    def test_the_composed_names_are_the_branded_ones(self) -> None:
        """A composed name is built from the brand, not written as a literal."""
        from rhosocial.agentplane_console.settings import Environment

        assert Environment({}, brand="ACME").name("ACCESS_COOKIE") == ("ACME_CONSOLE_ACCESS_COOKIE")
        assert Environment({}, brand="ACME").aliases("ACCESS_COOKIE") == (
            "CONSOLE_COOKIE",
            "ACME_CONSOLE_COOKIE",
        )
        assert Environment({}, brand="").brand == DEFAULT_BRAND
        assert APP_SEGMENT in Environment({}).name("PORT")
