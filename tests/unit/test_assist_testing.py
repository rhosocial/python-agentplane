# tests/unit/test_assist_testing.py
"""The publishable completion test doubles."""

from __future__ import annotations

from dataclasses import replace

import pytest

from rhosocial.agentplane import ValidationError
from rhosocial.agentplane.assist import (
    AsyncCompletionClient,
    AsyncScriptedCompletionClient,
    CompletionClient,
    PartCreated,
    Script,
    ScriptedCompletionClient,
    ScriptedErrorResult,
    ScriptedEvents,
    ScriptExhaustedError,
    TextPart,
)

from .assist_samples import sample_completion_request, sample_completion_result


def test_the_sync_client_returns_the_script_in_order_and_records_requests() -> None:
    first = sample_completion_result()
    second = replace(first, finish_reason="length")
    client = ScriptedCompletionClient([first, second])
    request_a = sample_completion_request()
    request_b = replace(request_a, temperature=0.9)

    assert client.complete(request_a) == first
    assert client.complete(request_b) == second
    assert client.requests == (request_a, request_b)
    assert client.remaining == 0


async def test_the_async_client_returns_the_script_in_order_and_records_requests() -> None:
    first = sample_completion_result()
    client = AsyncScriptedCompletionClient([first])
    request = sample_completion_request()

    assert await client.complete(request) == first
    assert client.requests == (request,)


def test_events_are_folded_into_a_result() -> None:
    client = ScriptedCompletionClient(
        [ScriptedEvents(events=(PartCreated(part=TextPart(id="t", text="answer")),))]
    )
    result = client.complete(sample_completion_request())
    assert [part.id for part in result.message.parts] == ["t"]
    assert result.finish_reason == "stop"


def test_an_error_result_is_returned_not_raised() -> None:
    client = ScriptedCompletionClient([ScriptedErrorResult("model overloaded")])
    result = client.complete(sample_completion_request())
    assert result.finish_reason == "error"
    assert result.message.parts[0] == TextPart(id="scripted-error", text="model overloaded")


def test_a_scripted_exception_propagates_and_is_recorded() -> None:
    failure = ValidationError("bad request")
    client = ScriptedCompletionClient([failure])
    request = sample_completion_request()

    with pytest.raises(ValidationError) as caught:
        client.complete(request)
    assert caught.value is failure
    assert client.requests == (request,)


def test_an_exhausted_script_raises_and_records_the_request() -> None:
    client = ScriptedCompletionClient([])
    request = sample_completion_request()

    with pytest.raises(ScriptExhaustedError):
        client.complete(request)
    assert client.requests == (request,)


def test_inconsistent_events_fail_when_the_entry_is_taken() -> None:
    client = ScriptedCompletionClient(
        [
            ScriptedEvents(
                events=(
                    PartCreated(part=TextPart(id="x", text="a")),
                    PartCreated(part=TextPart(id="x", text="b")),
                )
            )
        ]
    )
    with pytest.raises(ValidationError):
        client.complete(sample_completion_request())


def test_the_clients_satisfy_the_completion_protocols() -> None:
    assert isinstance(ScriptedCompletionClient([]), CompletionClient)
    assert isinstance(AsyncScriptedCompletionClient([]), AsyncCompletionClient)


def test_a_script_can_be_shared_between_clients() -> None:
    script = Script([sample_completion_result(), sample_completion_result()])
    first = ScriptedCompletionClient(script)
    second = ScriptedCompletionClient(script)

    first.complete(sample_completion_request())
    second.complete(sample_completion_request())

    assert len(script.requests) == 2
    assert script.remaining == 0


def test_scripted_entries_validate_their_content() -> None:
    with pytest.raises(ValueError):
        ScriptedEvents(events=(), finish_reason="")
    with pytest.raises(ValueError):
        ScriptedErrorResult("")
