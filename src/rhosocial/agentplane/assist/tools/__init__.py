# src/rhosocial/agentplane/assist/tools/__init__.py

"""Tool contracts plus the built-in tool implementations.

The contracts (calls, outcomes, registry, authorisation, budget) are
protocol-neutral. The built-ins are the local calculator and calendar; every
other tool is a port whose implementation the application supplies. The shell
never computes a tool result, it only displays what the backend returns.
"""

from __future__ import annotations

from .calculator import (
    AsyncCalculatorTool,
    Calculator,
    CalculatorError,
    CalculatorInput,
    CalculatorResult,
    CalculatorTool,
)
from .calendar_tool import (
    AsyncCalendarTool,
    CalendarError,
    CalendarInput,
    CalendarOperation,
    CalendarResult,
    CalendarTool,
    Clock,
    FixedClock,
    SystemClock,
)
from .contracts import (
    MAX_PREVIEW_CHARS,
    MAX_TITLE_CHARS,
    TOOL_NAME_PATTERN,
    AsyncToolExecutor,
    ChangeCard,
    ToolAuthorizer,
    ToolBudget,
    ToolCall,
    ToolCallDisplay,
    ToolExecutor,
    ToolOutcome,
    ToolRegistry,
    ToolSpec,
    ToolState,
)
from .files import LocalFileAccess
from .ports import (
    AsyncSearchPort,
    AsyncWeatherPort,
    FileAccessPort,
    FileContent,
    FileEntry,
    FileListing,
    FindFilesRequest,
    ReadFileRequest,
    SearchHit,
    SearchRequest,
    SearchResult,
    ShellOutput,
    ShellPort,
    ShellRequest,
    WeatherDay,
    WeatherForecast,
    WeatherRequest,
)
from .registry import BuiltinTools

__all__ = [
    "MAX_PREVIEW_CHARS",
    "MAX_TITLE_CHARS",
    "TOOL_NAME_PATTERN",
    "AsyncCalculatorTool",
    "AsyncCalendarTool",
    "AsyncSearchPort",
    "AsyncToolExecutor",
    "AsyncWeatherPort",
    "BuiltinTools",
    "Calculator",
    "CalculatorError",
    "CalculatorInput",
    "CalculatorResult",
    "CalculatorTool",
    "CalendarError",
    "CalendarInput",
    "CalendarOperation",
    "CalendarResult",
    "CalendarTool",
    "ChangeCard",
    "Clock",
    "FileAccessPort",
    "FileContent",
    "FileEntry",
    "FileListing",
    "FindFilesRequest",
    "FixedClock",
    "LocalFileAccess",
    "ReadFileRequest",
    "SearchHit",
    "SearchRequest",
    "SearchResult",
    "ShellOutput",
    "ShellPort",
    "ShellRequest",
    "SystemClock",
    "ToolAuthorizer",
    "ToolBudget",
    "ToolCall",
    "ToolCallDisplay",
    "ToolExecutor",
    "ToolOutcome",
    "ToolRegistry",
    "ToolSpec",
    "ToolState",
    "WeatherDay",
    "WeatherForecast",
    "WeatherRequest",
]
