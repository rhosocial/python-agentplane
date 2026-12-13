# src/rhosocial/agentplane/extras/pydantic.py

"""The Pydantic implementation of the ``InputModel`` contract.

Applications that already depend on Pydantic get validation and a JSON schema
for free; declaring an input is then just a model:

    class FindRunsInput(PydanticInput):
        repository: str = Field(description="owner/repo")
        limit: int = 10

Core stays dependency-free: this module is reachable only through the
``[pydantic]`` extra.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict

__all__ = ["PydanticInput"]


class PydanticInput(BaseModel):
    """An ``InputModel`` backed by Pydantic.

    ``extra="forbid"`` matches the framework's strictness: a typo in a field
    name is an error, not a silent default.
    """

    model_config = ConfigDict(extra="forbid")

    @classmethod
    def from_protocol_data(cls, raw: Mapping[str, Any]) -> PydanticInput:
        """Validate raw protocol data into this model.

        Pydantic's own error is translated into the framework's semantic
        ``ValidationError``, so a shell never has to know which validator an
        application chose.
        """
        from pydantic import ValidationError as PydanticValidationError

        from ..errors import ValidationError

        try:
            return cls.model_validate(dict(raw))
        except PydanticValidationError as exc:
            raise ValidationError(
                str(exc),
                details={"errors": exc.errors(include_url=False, include_input=False)},
            ) from exc

    @classmethod
    def protocol_schema(cls) -> dict[str, Any]:
        """The JSON schema MCP/REST/CLI generation reads."""
        return cls.model_json_schema()
