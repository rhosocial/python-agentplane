# tests/unit/test_assist_calculator.py
"""The whitelisted calculator: arithmetic, limits, and hostile expressions."""

from __future__ import annotations

import math

import pytest

from rhosocial.agentplane.assist.tools import (
    AsyncCalculatorTool,
    Calculator,
    CalculatorError,
    CalculatorTool,
    ToolCall,
    ToolState,
)


def _call(expression: object) -> ToolCall:
    return ToolCall(call_id="calc-1", name="calculator", arguments={"expression": expression})


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("2 + 3 * 4", 14.0),
        ("(2 + 3) * 4", 20.0),
        ("2 ** 3 ** 2", 512.0),  # power is right-associative
        ("-2 ** 2", -4.0),  # unary minus binds looser than power
        ("7 // 2", 3.0),
        ("7 % 4", 3.0),
        ("(1 + 2) / 2", 1.5),
        ("--3", 3.0),
    ],
)
def test_precedence_and_parentheses(expression: str, expected: float) -> None:
    assert Calculator().evaluate(expression).value == expected


def test_constants_and_functions() -> None:
    calculator = Calculator()
    assert calculator.evaluate("pi").value == pytest.approx(math.pi)
    assert calculator.evaluate("e").value == pytest.approx(math.e)
    assert calculator.evaluate("sqrt(9)").value == pytest.approx(3.0)
    assert calculator.evaluate("sin(pi / 2)").value == pytest.approx(1.0)  # radians
    assert calculator.evaluate("cos(0)").value == pytest.approx(1.0)
    assert calculator.evaluate("tan(0)").value == pytest.approx(0.0)
    assert calculator.evaluate("log(e)").value == pytest.approx(1.0)
    assert calculator.evaluate("exp(0)").value == pytest.approx(1.0)


@pytest.mark.parametrize(
    "expression",
    ["1 / 0", "1 // 0", "1 % 0", "sqrt(-1)", "log(0)", "log(-2)", "exp(1000)"],
)
def test_domain_and_zero_division_errors_are_typed(expression: str) -> None:
    with pytest.raises(CalculatorError):
        Calculator().evaluate(expression)


@pytest.mark.parametrize(
    "expression",
    [
        "__import__('os')",
        "open('/etc/passwd')",
        "max(1, 2)",
        "sqrt(4, 2)",
        "sqrt(x=4)",
        "(1).real",
        "pi.real",
        "[1, 2][0]",
        "lambda: 1",
        "'text'",
        "x",
        "True",
        "1 if 1 else 2",
        "2 ** 1000",
        "1e308 * 10",
    ],
)
def test_hostile_or_out_of_bounds_expressions_are_refused(expression: str) -> None:
    with pytest.raises(CalculatorError):
        Calculator().evaluate(expression)


def test_expression_length_is_bounded() -> None:
    with pytest.raises(CalculatorError):
        Calculator().evaluate("1+" * 200 + "1")


def test_result_reports_exact_and_rounded_values() -> None:
    result = Calculator().evaluate("1 / 3")
    assert result.value == pytest.approx(1 / 3)
    assert result.rounded == float(f"{result.value:.12g}")
    assert result.formatted == f"{result.rounded:.12g}"
    assert result.to_json() == {
        "expression": "1 / 3",
        "value": result.value,
        "rounded": result.rounded,
    }
    assert "exact" in result.render()


def test_tool_executes_and_returns_typed_outcome() -> None:
    tool = CalculatorTool()
    outcome = tool.execute(_call("2 + 2"))
    assert outcome.state is ToolState.COMPLETED
    assert "4" in outcome.content
    assert outcome.data["rounded"] == 4.0
    assert tool.spec.name == "calculator"
    assert tool.spec.required_scope == "assist.tools:call"


def test_tool_maps_calculator_errors_to_failed_outcomes() -> None:
    outcome = CalculatorTool().execute(_call("1 / 0"))
    assert outcome.state is ToolState.ERROR
    assert outcome.error


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"expression": "1", "extra": 2},
        {"expression": 3},
    ],
)
def test_tool_rejects_malformed_arguments(arguments: dict) -> None:
    call = ToolCall(call_id="calc-2", name="calculator", arguments=arguments)
    outcome = CalculatorTool().execute(call)
    assert outcome.state is ToolState.ERROR
    assert outcome.error


async def test_async_track_matches_the_sync_tool() -> None:
    tool = AsyncCalculatorTool()
    outcome = await tool.execute(_call("6 * 7"))
    assert outcome.state is ToolState.COMPLETED
    assert outcome.data["rounded"] == 42.0
    assert tool.spec == CalculatorTool.tool_spec()
