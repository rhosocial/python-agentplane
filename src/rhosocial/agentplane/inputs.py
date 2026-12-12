# src/rhosocial/agentplane/inputs.py

"""Protocol-neutral input contract.

Core defines only a typing.Protocol, so the framework stays dependency-free.
Validation is an application choice; the ``[pydantic]`` extra provides a default
implementation whose ``protocol_schema`` can feed REST/MCP/CLI/form generation.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol, TypeVar

InputT = TypeVar("InputT", bound="InputModel")


class InputModel(Protocol):
    """Parse raw protocol data into a validated input, and expose its schema."""

    @classmethod
    def from_protocol_data(cls: type[InputT], raw: Mapping[str, Any]) -> InputT: ...

    @classmethod
    def protocol_schema(cls) -> dict[str, Any]: ...


def parse_input(model: type[InputT] | None, raw: Mapping[str, Any] | None) -> InputT | None:
    """Parse when a model is declared, otherwise return ``None``."""
    if model is None or raw is None:
        return None
    return model.from_protocol_data(raw)
