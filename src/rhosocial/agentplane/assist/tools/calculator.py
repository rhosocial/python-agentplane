# src/rhosocial/agentplane/assist/tools/calculator.py

"""A whitelisted arithmetic calculator: parsed with ``ast``, never ``eval``.

The expression is parsed into a syntax tree and every node is checked against
a fixed whitelist while it is evaluated. There is no attribute access, no
subscripting, no name beyond ``pi``/``e`` and no call beyond the six listed
functions, so a hostile expression cannot reach the interpreter.

Angles are in radians, following :mod:`math`.
"""

from __future__ import annotations

import ast
import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any, ClassVar

from ...errors import ValidationError
from ..serialization import JsonShape
from .contracts import ToolCall, ToolOutcome, ToolSpec


class CalculatorError(ValidationError):
    """The expression is malformed, out of bounds, or outside the domain."""

    code = "calculator_error"


@dataclass(frozen=True)
class CalculatorResult:
    """One evaluated expression: the exact value and its rounded display form."""

    expression: str
    value: float
    significant_digits: int = 12

    def __post_init__(self) -> None:
        if not math.isfinite(self.value):
            raise CalculatorError("result is not a finite number")
        if self.significant_digits < 1:
            raise CalculatorError("significant digits must be positive")

    @property
    def rounded(self) -> float:
        """The value rounded to the display precision."""
        return float(f"{self.value:.{self.significant_digits}g}")

    @property
    def formatted(self) -> str:
        return f"{self.rounded:.{self.significant_digits}g}"

    def render(self) -> str:
        return f"{self.expression} = {self.formatted} (exact {self.value!r})"

    def to_json(self) -> dict[str, Any]:
        return {
            "expression": self.expression,
            "value": self.value,
            "rounded": self.rounded,
        }


@dataclass(frozen=True)
class Calculator:
    """Evaluates arithmetic over a fixed whitelist of nodes, names and calls."""

    FUNCTIONS: ClassVar[Mapping[str, Callable[[float], float]]] = MappingProxyType(
        {
            "sqrt": math.sqrt,
            "sin": math.sin,
            "cos": math.cos,
            "tan": math.tan,
            "log": math.log,
            "exp": math.exp,
        }
    )
    CONSTANTS: ClassVar[Mapping[str, float]] = MappingProxyType({"pi": math.pi, "e": math.e})
    MAX_EXPRESSION_CHARS: ClassVar[int] = 200
    MAX_NODES: ClassVar[int] = 120
    MAX_EXPONENT: ClassVar[float] = 100.0
    MAX_RESULT_MAGNITUDE: ClassVar[float] = 1e100

    def evaluate(self, expression: str) -> CalculatorResult:
        parsed = self.parse(expression)
        return CalculatorResult(expression=expression.strip(), value=self.value(parsed))

    def parse(self, expression: str) -> ast.Expression:
        """Parse the text into a syntax tree, enforcing the text limits."""
        if not isinstance(expression, str):
            raise CalculatorError("expression must be a string")
        text = expression.strip()
        if not text:
            raise CalculatorError("expression is empty")
        if len(text) > self.MAX_EXPRESSION_CHARS:
            raise CalculatorError(f"expression exceeds {self.MAX_EXPRESSION_CHARS} characters")
        try:
            tree = ast.parse(text, mode="eval")
        except SyntaxError as exc:
            raise CalculatorError(f"expression is not valid syntax: {exc.msg}") from exc
        if sum(1 for _ in ast.walk(tree)) > self.MAX_NODES:
            raise CalculatorError(f"expression exceeds {self.MAX_NODES} syntax nodes")
        return tree

    def value(self, node: ast.AST) -> float:
        """The numeric value of one whitelisted node, or a refusal."""
        if isinstance(node, ast.Expression):
            return self.value(node.body)
        if isinstance(node, ast.Constant):
            return self.constant(node)
        if isinstance(node, ast.Name):
            return self.name(node)
        if isinstance(node, ast.UnaryOp):
            return self.unary(node)
        if isinstance(node, ast.BinOp):
            return self.binary(node)
        if isinstance(node, ast.Call):
            return self.call(node)
        raise CalculatorError(f"{type(node).__name__} is not allowed")

    def constant(self, node: ast.Constant) -> float:
        if isinstance(node.value, bool) or not isinstance(node.value, (int, float)):
            raise CalculatorError("only real number literals are allowed")
        return self.checked(float(node.value))

    def name(self, node: ast.Name) -> float:
        try:
            return self.CONSTANTS[node.id]
        except KeyError:
            raise CalculatorError(f"unknown name {node.id!r}") from None

    def unary(self, node: ast.UnaryOp) -> float:
        operand = self.value(node.operand)
        if isinstance(node.op, ast.UAdd):
            return self.checked(operand)
        if isinstance(node.op, ast.USub):
            return self.checked(-operand)
        raise CalculatorError(f"unary operator {type(node.op).__name__} is not allowed")

    def binary(self, node: ast.BinOp) -> float:
        left = self.value(node.left)
        right = self.value(node.right)
        if isinstance(node.op, ast.Pow):
            return self.power(left, right)
        if isinstance(node.op, (ast.Div, ast.FloorDiv, ast.Mod)) and right == 0:
            raise CalculatorError("division by zero")
        try:
            if isinstance(node.op, ast.Add):
                result = left + right
            elif isinstance(node.op, ast.Sub):
                result = left - right
            elif isinstance(node.op, ast.Mult):
                result = left * right
            elif isinstance(node.op, ast.Div):
                result = left / right
            elif isinstance(node.op, ast.FloorDiv):
                result = left // right
            elif isinstance(node.op, ast.Mod):
                result = left % right
            else:
                raise CalculatorError(f"operator {type(node.op).__name__} is not allowed")
        except (OverflowError, ZeroDivisionError) as exc:
            raise CalculatorError(str(exc) or "arithmetic failed") from exc
        return self.checked(result)

    def power(self, base: float, exponent: float) -> float:
        if abs(exponent) > self.MAX_EXPONENT:
            raise CalculatorError(f"exponent magnitude exceeds {self.MAX_EXPONENT:g}")
        try:
            result = base**exponent
        except (OverflowError, ZeroDivisionError, ValueError) as exc:
            raise CalculatorError(str(exc) or "power failed") from exc
        if isinstance(result, complex):
            raise CalculatorError("result is not a real number")
        return self.checked(float(result))

    def call(self, node: ast.Call) -> float:
        if not isinstance(node.func, ast.Name):
            raise CalculatorError("only whitelisted function names may be called")
        function = self.FUNCTIONS.get(node.func.id)
        if function is None:
            raise CalculatorError(f"unknown function {node.func.id!r}")
        if node.keywords:
            raise CalculatorError("keyword arguments are not allowed")
        if len(node.args) != 1:
            raise CalculatorError(f"{node.func.id} takes exactly one argument")
        argument = self.value(node.args[0])
        try:
            result = function(argument)
        except ValueError as exc:
            raise CalculatorError(f"{node.func.id} is outside its domain: {exc}") from exc
        except OverflowError as exc:
            raise CalculatorError(f"{node.func.id} overflowed") from exc
        return self.checked(result)

    def checked(self, value: float) -> float:
        """Refuse non-finite and out-of-range results at every step."""
        if not math.isfinite(value):
            raise CalculatorError("result is not a finite number")
        if abs(value) > self.MAX_RESULT_MAGNITUDE:
            raise CalculatorError(f"result magnitude exceeds {self.MAX_RESULT_MAGNITUDE:g}")
        return value


@dataclass(frozen=True)
class CalculatorInput:
    """The calculator's typed arguments: exactly one expression string."""

    expression: str

    @classmethod
    def from_arguments(cls, arguments: Mapping[str, Any]) -> CalculatorInput:
        where = "calculator arguments"
        payload = JsonShape.fields(arguments, {"expression"}, where=where)
        return cls(expression=JsonShape.text(payload, "expression", where=where))


@dataclass(frozen=True)
class CalculatorEngine:
    """Track-neutral calculator tool: declaration and evaluation.

    It holds no track: ``execute`` is the only method each twin adds, so the
    sync and async tools share this engine instead of calling one another.
    """

    calculator: Calculator = field(default_factory=Calculator)

    @classmethod
    def tool_spec(cls) -> ToolSpec:
        return ToolSpec(
            name="calculator",
            description=(
                "Evaluate one arithmetic expression (+ - * / // % **, parentheses, "
                "unary signs, pi/e and sqrt/sin/cos/tan/log/exp in radians) and "
                "return the exact value with a 12-digit rounded value."
            ),
            schema={
                "type": "object",
                "properties": {
                    "expression": {
                        "type": "string",
                        "description": "The expression to evaluate, e.g. '2 * (3 + 4)'.",
                    }
                },
                "required": ["expression"],
                "additionalProperties": False,
            },
            required_scope="assist.tools:call",
        )

    @property
    def spec(self) -> ToolSpec:
        return self.tool_spec()

    def outcome(self, call: ToolCall) -> ToolOutcome:
        """Evaluate one call; a bad expression is a failed outcome, not a raise."""
        try:
            request = CalculatorInput.from_arguments(call.arguments)
            result = self.calculator.evaluate(request.expression)
        except (CalculatorError, ValueError, TypeError) as exc:
            return ToolOutcome.failed(str(exc))
        return ToolOutcome.ok(result.render(), data=result.to_json())


class CalculatorTool(CalculatorEngine):
    """The calculator as a synchronous tool executor.

    The shell only displays the outcome; evaluation stays server-side.
    """

    def execute(self, call: ToolCall) -> ToolOutcome:
        return self.outcome(call)


class AsyncCalculatorTool(CalculatorEngine):
    """The asynchronous twin of :class:`CalculatorTool`: same public methods."""

    async def execute(self, call: ToolCall) -> ToolOutcome:
        return self.outcome(call)
