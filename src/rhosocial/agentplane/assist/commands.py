# src/rhosocial/agentplane/assist/commands.py

"""Fixed command / skill declarations and their catalogue.

A command is server-owned: the prompt template lives here, never in the
client. ``label_key`` and ``description_key`` are translation keys, ``tools``
is the whitelist the command may use, and ``output_schema`` describes the
structured answer it promises.

The template may name only ``{context}`` and ``{input}``; a run fills them and
labels every assembled part with its trust -- the command text is server data,
while the context and the input are untrusted content. A catalogue is frozen
and a deployment may only hide commands from it: no request value can add a
command or rewrite a template.

``SkillTool`` is the on-demand loader of the enabled skills: its declaration
publishes only each skill's id and one-line description, and ``load`` returns
one skill's delimited instructions when the model asks for them.
"""

from __future__ import annotations

import json
import string
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any, ClassVar

from ..errors import ValidationError
from .serialization import SCHEMA_VERSION, JsonShape
from .tools import ToolCall, ToolOutcome, ToolSpec


class PromptTrust(str, Enum):
    """Who authored a prompt part: the server, or the content/reader."""

    SERVER_DATA = "server data"
    UNTRUSTED = "untrusted content"


class CommandPartKind(str, Enum):
    """What one assembled part carries; the value is its prompt label."""

    COMMAND = "command"
    CONTEXT = "context"
    INPUT = "input"

    @property
    def trust(self) -> PromptTrust:
        """The template is server data; everything substituted into it is not."""
        if self is CommandPartKind.COMMAND:
            return PromptTrust.SERVER_DATA
        return PromptTrust.UNTRUSTED


@dataclass(frozen=True)
class CommandPart:
    """One labelled part of an assembled command prompt.

    ``trust`` is derived from ``kind``, so a context part can never be
    assembled as server data: there is no field to get wrong.
    """

    kind: CommandPartKind
    text: str

    def __post_init__(self) -> None:
        if not isinstance(self.kind, CommandPartKind):
            raise ValidationError(f"command part kind must be a CommandPartKind, got {self.kind!r}")
        if not isinstance(self.text, str):
            raise ValidationError("command part text must be a string")

    @property
    def trust(self) -> PromptTrust:
        return self.kind.trust

    def rendered(self) -> str:
        """The part with its trust label, as it enters the prompt."""
        return f"[{self.kind.value} | {self.trust.value}]\n{self.text}"


@dataclass(frozen=True)
class CommandSpec:
    """One fixed command's declaration.

    ``prompt_template`` is server-owned and names only ``{context}`` and
    ``{input}``, each at most once and without attribute access, conversion or
    format spec. ``tools`` is a whitelist of tool names, ``output_schema`` a
    JSON schema of the answer (empty when the command promises no shape), and
    ``max_context_chars`` the command's own context allowance.
    """

    PLACEHOLDERS: ClassVar[frozenset[str]] = frozenset({"context", "input"})

    id: str
    label_key: str
    required_scope: str
    prompt_template: str
    tools: frozenset[str]
    output_schema: Mapping[str, Any]
    max_context_chars: int
    #: Appended with a default so existing declarations and payloads stay valid.
    description_key: str = ""

    def __post_init__(self) -> None:
        if not self.id:
            raise ValidationError("command spec needs a non-empty id")
        if not self.label_key:
            raise ValidationError("command spec needs a non-empty label_key")
        if not isinstance(self.description_key, str):
            raise ValidationError("command description_key must be a string")
        if not self.required_scope:
            raise ValidationError("command spec needs a non-empty required_scope")
        if not self.prompt_template:
            raise ValidationError("command spec needs a non-empty prompt_template")
        self.parse_template(self.prompt_template)
        tools = frozenset(self.tools)
        if any(not isinstance(name, str) or not name for name in tools):
            raise ValidationError("command tool names must be non-empty strings")
        object.__setattr__(self, "tools", tools)
        object.__setattr__(
            self,
            "output_schema",
            JsonShape.native(self.output_schema, where="command output_schema"),
        )
        if self.max_context_chars <= 0:
            raise ValidationError("command max_context_chars must be positive")

    @classmethod
    def parse_template(cls, template: str) -> tuple[tuple[str, str | None], ...]:
        """Split a template into literal text and placeholder names.

        Only :attr:`PLACEHOLDERS` are accepted, each at most once; ``{{`` and
        ``}}`` are literal braces. An invalid format string is a declaration
        error, not something to discover when a run renders it.
        """
        try:
            parsed = tuple(string.Formatter().parse(template))
        except ValueError as exc:
            raise ValidationError(
                f"command prompt_template is not a valid template: {exc}"
            ) from exc
        seen: set[str] = set()
        segments: list[tuple[str, str | None]] = []
        for literal, name, spec, conversion in parsed:
            if name is None:
                segments.append((literal, None))
                continue
            if name not in cls.PLACEHOLDERS:
                raise ValidationError(
                    f"command prompt_template placeholder {{{name}}} is not one of "
                    f"{sorted(cls.PLACEHOLDERS)}"
                )
            if spec or conversion:
                raise ValidationError(
                    f"command prompt_template placeholder {{{name}}} takes no format spec"
                )
            if name in seen:
                raise ValidationError(f"command prompt_template names {{{name}}} more than once")
            seen.add(name)
            segments.append((literal, name))
        return tuple(segments)

    def template_segments(self) -> tuple[tuple[str, str | None], ...]:
        """This command's template, split into literal text and placeholder names."""
        return self.parse_template(self.prompt_template)

    def render(self, *, context: str = "", user_input: str = "") -> str:
        """The template with both slots filled, as plain text (no trust labels).

        ``{input}`` is filled from ``user_input``; the parameter is not named
        ``input`` so the method does not shadow the builtin.
        """
        return self.prompt_template.format(context=context, input=user_input)

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "id": self.id,
            "label_key": self.label_key,
            "description_key": self.description_key,
            "required_scope": self.required_scope,
            "prompt_template": self.prompt_template,
            "tools": sorted(self.tools),
            "output_schema": JsonShape.encode(self.output_schema),
            "max_context_chars": self.max_context_chars,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> CommandSpec:
        where = "command spec"
        payload = JsonShape.fields(
            data,
            {
                "schema_version",
                "id",
                "label_key",
                "required_scope",
                "prompt_template",
                "tools",
                "output_schema",
                "max_context_chars",
            },
            optional={"description_key"},
            where=where,
        )
        JsonShape.version(payload, where=where)
        return cls(
            id=JsonShape.text(payload, "id", where=where),
            label_key=JsonShape.text(payload, "label_key", where=where),
            description_key=JsonShape.optional_text(payload, "description_key", where=where) or "",
            required_scope=JsonShape.text(payload, "required_scope", where=where),
            prompt_template=JsonShape.text(payload, "prompt_template", where=where),
            tools=frozenset(JsonShape.items(payload, "tools", where=where)),
            output_schema=JsonShape.object(
                payload.get("output_schema"), where=f"{where}.output_schema"
            ),
            max_context_chars=JsonShape.integer(payload, "max_context_chars", where=where),
        )


@dataclass(frozen=True)
class CommandRegistry:
    """The server-declared command catalogue; a deployment may only hide.

    The registry is frozen and its commands are frozen: adding a command means
    editing the server's own catalogue, never a request value. ``without``
    returns a smaller catalogue and refuses an unknown id, so hiding can never
    accidentally declare something.
    """

    commands: tuple[CommandSpec, ...] = ()

    def __post_init__(self) -> None:
        commands = tuple(self.commands)
        for command in commands:
            if not isinstance(command, CommandSpec):
                raise ValidationError(f"command registry holds CommandSpec values, got {command!r}")
        ids = [command.id for command in commands]
        if len(set(ids)) != len(ids):
            raise ValidationError("command ids must be unique")
        object.__setattr__(self, "commands", commands)

    @classmethod
    def standard(cls) -> CommandRegistry:
        """The framework's catalogue: empty, because commands belong to applications.

        A command's template, scope and tools encode a domain, and the
        framework declares none -- its consumers already have their own
        catalogues. ``standard`` is the base a deployment composes its own
        declarations onto, not a hidden product surface.
        """
        return cls()

    def __bool__(self) -> bool:
        return bool(self.commands)

    def __len__(self) -> int:
        return len(self.commands)

    @property
    def ids(self) -> tuple[str, ...]:
        """The declared ids, in catalogue order."""
        return tuple(command.id for command in self.commands)

    def find(self, command_id: str) -> CommandSpec | None:
        """The declared command with this id, or ``None``."""
        return next((command for command in self.commands if command.id == command_id), None)

    def command(self, command_id: str) -> CommandSpec:
        """The declared command with this id, or ``KeyError``."""
        found = self.find(command_id)
        if found is None:
            raise KeyError(f"no command {command_id!r}")
        return found

    def without(self, *command_ids: str) -> CommandRegistry:
        """A smaller catalogue hiding these commands; unknown ids are refused."""
        known = set(self.ids)
        unknown = set(command_ids) - known
        if unknown:
            raise KeyError(f"no command {sorted(unknown)[0]!r}")
        hidden = set(command_ids)
        return type(self)(
            commands=tuple(command for command in self.commands if command.id not in hidden)
        )

    def read_only(self) -> tuple[CommandSpec, ...]:
        """The commands that may call no tool, hence change nothing."""
        return tuple(command for command in self.commands if not command.tools)

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "commands": [command.to_json() for command in self.commands],
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> CommandRegistry:
        where = "command registry"
        payload = JsonShape.fields(data, {"schema_version", "commands"}, where=where)
        JsonShape.version(payload, where=where)
        return cls(
            commands=tuple(
                CommandSpec.from_json(item)
                for item in JsonShape.items(payload, "commands", where=where)
            )
        )


@dataclass(frozen=True)
class SkillTool:
    """The on-demand loader of the enabled skills, as one tool declaration.

    ``registry`` is the enabled subset: hiding a skill from it removes the
    skill from the declaration, from ``load`` and from ``invoke``. The
    declaration publishes only ids and one-line descriptions; a skill's
    instructions enter the context when the model calls the tool, never before.
    """

    NAME: ClassVar[str] = "skill"
    ARGUMENT: ClassVar[str] = "id"
    HEADER: ClassVar[str] = "Load one skill's instructions into this conversation before using it."
    AVAILABLE: ClassVar[str] = "Available skills:"
    NONE: ClassVar[str] = "No skills are enabled."
    BEGIN: ClassVar[str] = "----- BEGIN SKILL {id} -----"
    END: ClassVar[str] = "----- END SKILL {id} -----"

    registry: CommandRegistry

    def __post_init__(self) -> None:
        if not isinstance(self.registry, CommandRegistry):
            raise ValidationError(f"skill tool needs a CommandRegistry, got {self.registry!r}")

    def skills(self) -> tuple[CommandSpec, ...]:
        """The enabled skills, in catalogue order (the only thing published)."""
        return self.registry.commands

    def describe(self, command: CommandSpec) -> str:
        """The one-line description of one skill; the surface translates the key."""
        return command.description_key or command.label_key

    def spec(self) -> ToolSpec:
        """The loader's declaration over the enabled skills."""
        lines = "\n".join(f"- {command.id}: {self.describe(command)}" for command in self.skills())
        description = (
            f"{self.HEADER}\n{self.AVAILABLE}\n{lines}" if lines else f"{self.HEADER}\n{self.NONE}"
        )
        return ToolSpec(
            name=self.NAME,
            description=description,
            schema={
                "type": "object",
                "properties": {
                    self.ARGUMENT: {"type": "string", "enum": list(self.registry.ids)},
                },
                "required": [self.ARGUMENT],
                "additionalProperties": False,
            },
        )

    def load(self, skill_id: str) -> str:
        """One enabled skill's delimited instructions; unknown ids are refused.

        The template is returned as instructions with its slots described,
        not filled with the conversation: the material arrives later, through
        :class:`CommandRun`, so nothing is sent to the model twice.
        """
        command = self.registry.command(skill_id)
        instructions = command.render(
            context="(the context provided with this skill)",
            user_input="(the user's request, if any)",
        )
        begin = self.BEGIN.format(id=command.id)
        end = self.END.format(id=command.id)
        return f"{begin}\n{instructions}\n{end}"

    def invoke(self, call: ToolCall) -> ToolOutcome:
        """The tool-shaped form of :meth:`load`: a refusal is an outcome, not a raise."""
        raw = call.arguments.get(self.ARGUMENT, "")
        skill_id = raw if isinstance(raw, str) else ""
        if self.registry.find(skill_id) is None:
            return ToolOutcome.refused("that skill is not enabled in this session")
        return ToolOutcome.ok(self.load(skill_id), data={"skill": skill_id})


class JsonSchemaCheck:
    """Validate one decoded JSON value against the schema subset commands use.

    A command's schema is a server declaration, not untrusted input, so only
    the documented keywords are interpreted and an unknown keyword is ignored
    instead of trusted: ``type`` (one name or a list), ``properties``,
    ``required``, ``additionalProperties`` (bool or schema), ``items``,
    ``enum``, ``minLength``, ``maxLength``, ``minimum`` and ``maximum``.
    """

    TYPE_NAMES: ClassVar[Mapping[str, tuple[type, ...]]] = {
        "object": (dict,),
        "array": (list,),
        "string": (str,),
        "integer": (int,),
        "number": (int, float),
        "boolean": (bool,),
        "null": (type(None),),
    }

    @classmethod
    def problems(
        cls,
        value: Any,
        schema: Mapping[str, Any],
        *,
        where: str = "$",
    ) -> tuple[str, ...]:
        """Every mismatch of *value* against *schema*, as bounded one-liners."""
        if not schema:
            return ()
        found: list[str] = []
        expected = schema.get("type")
        if expected is not None:
            names = (expected,) if isinstance(expected, str) else tuple(expected)
            if not cls.matches(value, names):
                return (f"{where}: expected {' or '.join(names)}",)
        allowed = schema.get("enum")
        if isinstance(allowed, list) and value not in allowed:
            found.append(f"{where}: not one of the allowed values")
        if isinstance(value, str):
            minimum_length = schema.get("minLength")
            if isinstance(minimum_length, int) and len(value) < minimum_length:
                found.append(f"{where}: shorter than {minimum_length}")
            maximum_length = schema.get("maxLength")
            if isinstance(maximum_length, int) and len(value) > maximum_length:
                found.append(f"{where}: longer than {maximum_length}")
        if isinstance(value, Mapping):
            found.extend(cls.object_problems(value, schema, where=where))
        elif isinstance(value, list):
            found.extend(cls.array_problems(value, schema, where=where))
        elif not isinstance(value, bool) and isinstance(value, (int, float)):
            found.extend(cls.number_problems(value, schema, where=where))
        return tuple(found)

    @classmethod
    def matches(cls, value: Any, names: Sequence[str]) -> bool:
        """Whether *value* is one of the named JSON types (bool is not a number)."""
        for name in names:
            types = cls.TYPE_NAMES.get(name)
            if types is None:
                continue
            if name in ("integer", "number") and isinstance(value, bool):
                continue
            if isinstance(value, types):
                return True
        return False

    @classmethod
    def object_problems(
        cls,
        value: Mapping[str, Any],
        schema: Mapping[str, Any],
        *,
        where: str,
    ) -> tuple[str, ...]:
        """Required fields, known properties and the additional-properties policy."""
        found: list[str] = []
        required = schema.get("required")
        if isinstance(required, (list, tuple)):
            for name in required:
                if name not in value:
                    found.append(f"{where}: missing {name}")
        properties = schema.get("properties")
        declared = properties if isinstance(properties, Mapping) else {}
        additional = schema.get("additionalProperties", True)
        for name, item in value.items():
            child = f"{where}.{name}"
            if name in declared:
                found.extend(cls.problems(item, declared[name], where=child))
            elif additional is False:
                found.append(f"{child}: unexpected field")
            elif isinstance(additional, Mapping):
                found.extend(cls.problems(item, additional, where=child))
        return tuple(found)

    @classmethod
    def array_problems(
        cls,
        value: Sequence[Any],
        schema: Mapping[str, Any],
        *,
        where: str,
    ) -> tuple[str, ...]:
        """Validate every item against the declared ``items`` schema."""
        items = schema.get("items")
        if not isinstance(items, Mapping):
            return ()
        found: list[str] = []
        for index, item in enumerate(value):
            found.extend(cls.problems(item, items, where=f"{where}[{index}]"))
        return tuple(found)

    @classmethod
    def number_problems(
        cls,
        value: int | float,
        schema: Mapping[str, Any],
        *,
        where: str,
    ) -> tuple[str, ...]:
        """The inclusive bounds of a number."""
        found: list[str] = []
        minimum = schema.get("minimum")
        if isinstance(minimum, (int, float)) and value < minimum:
            found.append(f"{where}: below {minimum}")
        maximum = schema.get("maximum")
        if isinstance(maximum, (int, float)) and value > maximum:
            found.append(f"{where}: above {maximum}")
        return tuple(found)


@dataclass(frozen=True)
class CommandRun:
    """One command invocation assembled from typed parts, ready for a model.

    The run is a value: assembling it mutates nothing. Its whole prompt --
    instructions, input and the context -- stays within the command's
    ``max_context_chars``: the context is clipped (the tail is kept and the
    clip is marked), while instructions plus input that already overflow are
    refused at construction. :meth:`parse_output` validates a model reply
    against the command's declared JSON schema instead of accepting free text.
    """

    SEPARATOR: ClassVar[str] = "\n\n"
    CLIP_MARKER: ClassVar[str] = "[... earlier material omitted ...]\n"

    command: CommandSpec
    context: str = ""
    #: Fills ``{input}``; not named ``input`` so it never shadows the builtin.
    user_input: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.command, CommandSpec):
            raise ValidationError(f"command run needs a CommandSpec, got {self.command!r}")
        if not isinstance(self.context, str):
            raise ValidationError("command run context must be a string")
        if not isinstance(self.user_input, str):
            raise ValidationError("command run input must be a string")
        assembled = len(self.skeleton())
        if assembled > self.command.max_context_chars:
            raise ValidationError(
                f"command {self.command.id!r} carries at most "
                f"{self.command.max_context_chars} characters, the run's "
                f"instructions and input assemble {assembled}"
            )

    def skeleton(self) -> str:
        """The prompt without context: everything the run always carries."""
        return self.render(context="")

    def render(self, *, context: str) -> str:
        """The prompt for an exact context value, joined with trust labels."""
        return self.SEPARATOR.join(part.rendered() for part in self.parts(context=context))

    def context_room(self) -> int:
        """Characters the context part may take within the command's allowance."""
        label = CommandPart(kind=CommandPartKind.CONTEXT, text="").rendered()
        return (
            self.command.max_context_chars - len(self.skeleton()) - len(self.SEPARATOR) - len(label)
        )

    def bounded_context(self) -> str:
        """The context clipped to the allowance; the tail is kept, the clip marked."""
        if not self.context:
            return ""
        room = self.context_room()
        if len(self.context) <= room:
            return self.context
        if room <= 0:
            return ""
        marker = self.CLIP_MARKER
        if room <= len(marker):
            return self.context[-room:]
        return marker + self.context[-(room - len(marker)) :]

    def parts(self, *, context: str | None = None) -> tuple[CommandPart, ...]:
        """The labelled parts, in template order; ``context`` overrides the run's own."""
        chosen = self.bounded_context() if context is None else context
        segments = self.command.template_segments()
        names = {name for _, name in segments if name is not None}
        parts: list[CommandPart] = []
        for literal, name in segments:
            if literal:
                parts.append(CommandPart(kind=CommandPartKind.COMMAND, text=literal))
            if name == "context" and chosen:
                parts.append(CommandPart(kind=CommandPartKind.CONTEXT, text=chosen))
            elif name == "input" and self.user_input:
                parts.append(CommandPart(kind=CommandPartKind.INPUT, text=self.user_input))
        if chosen and "context" not in names:
            parts.append(CommandPart(kind=CommandPartKind.CONTEXT, text=chosen))
        if self.user_input and "input" not in names:
            parts.append(CommandPart(kind=CommandPartKind.INPUT, text=self.user_input))
        return tuple(parts)

    def prompt(self) -> str:
        """The assembled prompt, with the context bounded to the allowance."""
        return self.SEPARATOR.join(part.rendered() for part in self.parts())

    def parse_output(self, payload: str | Mapping[str, Any]) -> dict[str, Any]:
        """Validate a model reply against the command's output schema.

        A JSON string or an already-decoded mapping is accepted; a non-JSON
        string, a non-object value or any schema mismatch is refused. The
        schema subset is documented on :class:`JsonSchemaCheck`; an empty
        schema accepts any JSON object.
        """
        data: Any = payload
        if isinstance(payload, str):
            try:
                data = json.loads(payload)
            except json.JSONDecodeError as exc:
                raise ValidationError(f"output of {self.command.id!r} is not JSON: {exc}") from exc
        if not isinstance(data, Mapping):
            raise ValidationError(f"output of {self.command.id!r} is a JSON object")
        decoded = JsonShape.object(data, where="command output")
        problems = JsonSchemaCheck.problems(decoded, self.command.output_schema)
        if problems:
            raise ValidationError(
                f"output of {self.command.id!r} does not match its schema",
                details={"problems": list(problems)},
            )
        return decoded
