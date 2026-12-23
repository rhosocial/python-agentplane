# src/rhosocial/agentplane/assist/tools/registry.py

"""Assembly of the built-in tool registry.

Only the local, side-effect-free tools are on by default. Every port-backed
tool is registered only when the application passes an implementation, and
the shell port has no default implementation at all.
"""

from __future__ import annotations

from .calculator import CalculatorTool
from .calendar_tool import CalendarTool
from .contracts import ToolAuthorizer, ToolRegistry, ToolSpec
from .ports import AsyncSearchPort, AsyncWeatherPort, FileAccessPort, ShellPort


class BuiltinTools:
    """The built-in tool catalogue and the registry factory that assembles it."""

    @staticmethod
    def builtin_registry(
        authorizer: ToolAuthorizer,
        *,
        search: AsyncSearchPort | None = None,
        weather: AsyncWeatherPort | None = None,
        files: FileAccessPort | None = None,
        shell: ShellPort | None = None,
    ) -> ToolRegistry:
        """Declare the built-ins; port-backed tools only when implemented.

        Calculator and calendar are always present. Search, weather, files and
        shell appear only when the caller passes an implementation, and shell
        has no default implementation anywhere in this package.

        The registry declares tools; execution comes from the tool objects
        (``CalculatorTool``, ``CalendarTool``, the port implementations).
        """
        specs: dict[str, ToolSpec] = {}
        for spec in (CalculatorTool.tool_spec(), CalendarTool.tool_spec()):
            specs[spec.name] = spec
        if search is not None:
            specs[AsyncSearchPort.SPEC.name] = AsyncSearchPort.SPEC
        if weather is not None:
            specs[AsyncWeatherPort.SPEC.name] = AsyncWeatherPort.SPEC
        if files is not None:
            specs[FileAccessPort.SPEC.name] = FileAccessPort.SPEC
        if shell is not None:
            specs[ShellPort.SPEC.name] = ShellPort.SPEC
        return ToolRegistry(specs=specs, authorizer=authorizer)
