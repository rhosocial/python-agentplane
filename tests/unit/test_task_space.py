# tests/unit/test_task_space.py
"""Task-space contracts, version catalog, runtime state machine and gate."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from typing import Any

import pytest
from pydantic import ValidationError as PydanticValidationError

from rhosocial.agentplane.assist.tools import FixedClock, ToolRegistry, ToolSpec
from rhosocial.agentplane.errors import ValidationError
from rhosocial.agentplane.task_space import (
    MAX_ANNOTATION_INTEGER_DIGITS,
    MAX_ANNOTATION_VALUE_LENGTH,
    MAX_NOTE_MESSAGE_LENGTH,
    MAX_RUN_ANNOTATIONS,
    MAX_RUN_ANNOTATIONS_BYTES,
    AsyncInMemoryTaskRunStore,
    AsyncInMemoryTaskSpaceCatalog,
    AsyncTaskSpaceRuntime,
    InMemoryTaskRunStore,
    InMemoryTaskSpaceCatalog,
    TaskArtifactRef,
    TaskCandidate,
    TaskClarificationTurn,
    TaskCreatedEventPayload,
    TaskEvent,
    TaskEventDraft,
    TaskEventKind,
    TaskGateDecision,
    TaskIntake,
    TaskIntakeStatus,
    TaskLimitExceeded,
    TaskLimits,
    TaskModelUsage,
    TaskNoteEventPayload,
    TaskOpenRequest,
    TaskPayloadSchema,
    TaskRun,
    TaskRunAnnotations,
    TaskRunCommit,
    TaskRunConflict,
    TaskRunExpired,
    TaskRunState,
    TaskRunStateConflict,
    TaskSpaceBinding,
    TaskSpaceDefinition,
    TaskSpaceMachine,
    TaskSpaceRuntime,
    TaskSpaceStatus,
    TaskSpaceVersion,
    TaskSpaceVersionConflict,
    TaskSpaceVersionUnavailable,
    TaskStartedEventPayload,
    TaskStepAttemptConflict,
    TaskStepCompletion,
    TaskStepKind,
    TaskStepRecordDraft,
    TaskStepRecordedEventPayload,
    TaskStepSpec,
    TaskStepStatus,
    TaskToolCallRecordedEventPayload,
    TaskToolGate,
    TaskToolInvocation,
    TaskTransition,
    TaskTransitionCondition,
    TaskTypeNotDeclared,
    TaskTypeSpec,
    TaskWait,
    TaskWaitingInputEventPayload,
    TaskWaitKind,
    TaskWorkflow,
)

T0 = datetime(2026, 2, 1, tzinfo=timezone.utc)


class MutableClock:
    """A test clock whose instant can be moved forward."""

    def __init__(self, instant: datetime) -> None:
        self.instant = instant

    def now(self, tz: timezone | None = None) -> datetime:
        if tz is None:
            return self.instant
        return self.instant.astimezone(tz)


class SubjectAuthorizer:
    """Test authorizer with optional subject denial and an extra scope demand."""

    def __init__(self, *, denied: tuple[str, ...] = (), extra: str | None = None) -> None:
        self.denied = set(denied)
        self.extra = extra
        self.last_scopes: frozenset[str] = frozenset()

    def permits(self, spec: ToolSpec, *, subject: str, scopes: frozenset[str]) -> bool:
        self.last_scopes = scopes
        if subject in self.denied:
            return False
        if self.extra is not None and self.extra not in scopes:
            return False
        return True


def sample_definition(
    *,
    agent_id: str = "agent-1",
    title: str = "demo",
    parameter_name: str = "repo",
    ttl_seconds: int = 3600,
    max_steps: int = 5,
    max_tool_calls: int = 2,
    allowed_tools: tuple[str, ...] = ("search",),
    allowed_scopes: tuple[str, ...] = ("repo:read", "repo:write"),
    catalog_version: str = "",
    variable_slots: tuple[str, ...] = (),
) -> TaskSpaceDefinition:
    workflow = TaskWorkflow(
        entry_step_id="gather",
        steps=(
            TaskStepSpec(step_id="gather", kind=TaskStepKind.TOOL, ref_id="search"),
            TaskStepSpec(step_id="apply", kind=TaskStepKind.ACTION, ref_id="apply_change"),
        ),
        transitions=(
            TaskTransition(
                from_step_id="gather",
                condition=TaskTransitionCondition.COMPLETED,
                to_step_id="apply",
            ),
        ),
    )
    task_type = TaskTypeSpec(
        task_type_id="change",
        description="change one repository",
        parameter_schema={
            "type": "object",
            "properties": {
                parameter_name: {"type": "string", "minLength": 1},
                "count": {"type": "integer", "minimum": 1, "maximum": 10},
            },
            "required": [parameter_name],
            "additionalProperties": False,
        },
        workflow=workflow,
        allowed_tools=allowed_tools,
        allowed_scopes=allowed_scopes,
        output_schema={
            "type": "object",
            "properties": {"ok": {"type": "boolean"}},
            "required": ["ok"],
            "additionalProperties": False,
        },
        limits=TaskLimits(
            ttl_seconds=ttl_seconds,
            max_steps=max_steps,
            max_tool_calls=max_tool_calls,
        ),
        catalog_version=catalog_version,
        variable_slots=variable_slots,
    )
    return TaskSpaceDefinition(agent_id=agent_id, title=title, task_types=(task_type,))


def make_version(
    version: int = 1,
    *,
    agent_id: str = "agent-1",
    created_at: datetime | None = None,
    **definition_options: Any,
) -> TaskSpaceVersion:
    at = created_at or T0 - timedelta(days=1)
    return TaskSpaceVersion(
        agent_id=agent_id,
        version=version,
        definition=sample_definition(agent_id=agent_id, **definition_options),
        created_at=at,
    )


def activated_catalog(version: TaskSpaceVersion | None = None) -> InMemoryTaskSpaceCatalog:
    target = version or make_version(1)
    catalog = InMemoryTaskSpaceCatalog()
    catalog.add(target)
    at = target.created_at
    catalog.transition(target.agent_id, target.version, TaskSpaceStatus.VALIDATED, at=at)
    catalog.transition(
        target.agent_id,
        target.version,
        TaskSpaceStatus.ACTIVE,
        at=at + timedelta(seconds=1),
    )
    return catalog


def sample_registry(
    *,
    denied: tuple[str, ...] = (),
    extra: str | None = None,
) -> tuple[ToolRegistry, SubjectAuthorizer]:
    authorizer = SubjectAuthorizer(denied=denied, extra=extra)
    registry = ToolRegistry(
        specs={
            "search": ToolSpec(
                name="search",
                description="search repositories",
                schema={"type": "object"},
                required_scope="repo:read",
            ),
            "lookup": ToolSpec(
                name="lookup",
                description="lookup metadata",
                schema={"type": "object"},
            ),
        },
        authorizer=authorizer,
    )
    return registry, authorizer


def open_run(
    catalog: InMemoryTaskSpaceCatalog | None = None,
    *,
    clock: Any = None,
    subject: str = "alice",
    parameters: dict[str, Any] | None = None,
    user_scopes: tuple[str, ...] = ("repo:read", "repo:write", "other"),
    permission_ttl_seconds: int | None = None,
    expected_revision: int | None = None,
) -> tuple[TaskSpaceRuntime, InMemoryTaskRunStore, TaskRun]:
    target_catalog = catalog or activated_catalog()
    store = InMemoryTaskRunStore()
    runtime = TaskSpaceRuntime(
        agent_id="agent-1",
        catalog=target_catalog,
        store=store,
        clock=clock or FixedClock(instant=T0),
    )
    run = runtime.open(
        TaskOpenRequest(
            task_type_id="change",
            subject=subject,
            parameters=parameters if parameters is not None else {"repo": "acme/app"},
            user_scopes=user_scopes,
            permission_ttl_seconds=permission_ttl_seconds,
        )
    )
    if expected_revision is not None:
        run = runtime.start(run.run_id, expected_revision=run.revision)
    return runtime, store, run


def test_contracts_round_trip_through_json_text() -> None:
    catalog = activated_catalog()
    runtime, store, run = open_run(catalog)
    run = runtime.start(run.run_id, expected_revision=0)
    events = runtime.events_after(run.run_id, 0, limit=10)
    assert events

    version = catalog.get("agent-1", 1)
    assert version is not None
    samples: list[tuple[Any, Any]] = [
        (version.definition, TaskSpaceDefinition.from_json),
        (version, TaskSpaceVersion.from_json),
        (run, TaskRun.from_json),
        (events[0], TaskEvent.from_json),
        (TaskOpenRequest(task_type_id="change", subject="alice"), TaskOpenRequest.from_json),
        (
            TaskGateDecision(allowed=True, effective_scopes=("repo:read",)),
            TaskGateDecision.from_json,
        ),
    ]
    for value, decoder in samples:
        payload = value.to_json()
        assert payload["schema_version"] == 1
        text = json.dumps(payload)
        assert json.loads(text) == payload
        assert decoder(json.loads(text)) == value

    payload = TaskOpenRequest(task_type_id="change", subject="alice").to_json()
    with pytest.raises(PydanticValidationError):
        TaskOpenRequest.from_json({**payload, "unexpected": 1})
    with pytest.raises(PydanticValidationError):
        TaskOpenRequest.from_json({**payload, "schema_version": 2})
    # Events stored by the reference store are numbered contiguously.
    assert [event.seq for event in events] == [1, 2]


def test_definition_rejects_open_schemas_and_invalid_workflow_graphs() -> None:
    open_schema = {
        "type": "object",
        "properties": {"repo": {"type": "string"}},
        "additionalProperties": True,
    }
    task_type = sample_definition().task_types[0]
    with pytest.raises(PydanticValidationError):
        TaskTypeSpec.model_validate({**task_type.model_dump(), "parameter_schema": open_schema})

    with pytest.raises(PydanticValidationError):
        TaskWorkflow(
            entry_step_id="gather",
            steps=(
                TaskStepSpec(step_id="gather", kind=TaskStepKind.TOOL, ref_id="search"),
                TaskStepSpec(step_id="extra", kind=TaskStepKind.ACTION, ref_id="apply_change"),
            ),
        )

    with pytest.raises(PydanticValidationError):
        TaskWorkflow(
            entry_step_id="gather",
            steps=(
                TaskStepSpec(step_id="gather", kind=TaskStepKind.TOOL, ref_id="search"),
                TaskStepSpec(step_id="apply", kind=TaskStepKind.ACTION, ref_id="apply_change"),
            ),
            transitions=(
                TaskTransition(
                    from_step_id="gather",
                    condition=TaskTransitionCondition.COMPLETED,
                    to_step_id="apply",
                ),
                TaskTransition(
                    from_step_id="gather",
                    condition=TaskTransitionCondition.COMPLETED,
                    to_step_id=None,
                ),
            ),
        )

    with pytest.raises(PydanticValidationError):
        TaskTypeSpec(
            task_type_id="change",
            description="uses an undeclared tool",
            parameter_schema={
                "type": "object",
                "properties": {},
                "additionalProperties": False,
            },
            workflow=TaskWorkflow(
                entry_step_id="gather",
                steps=(TaskStepSpec(step_id="gather", kind=TaskStepKind.TOOL, ref_id="search"),),
            ),
            allowed_tools=(),
        )


def test_snapshots_isolate_internal_definitions_runs_and_events() -> None:
    catalog = activated_catalog()
    version = catalog.get("agent-1", 1)
    assert version is not None
    original_hash = version.content_hash
    version.definition.task_types[0].parameter_schema["properties"]["hacked"] = {"type": "string"}
    assert catalog.get("agent-1", 1).content_hash == original_hash
    assert (
        "hacked"
        not in catalog.get("agent-1", 1).definition.task_types[0].parameter_schema["properties"]
    )

    runtime, _, run = open_run(catalog)
    snapshot = runtime.get(run.run_id)
    snapshot.parameters["repo"] = "hacked/repo"
    assert runtime.get(run.run_id).parameters == {"repo": "acme/app"}
    events = runtime.events_after(run.run_id, 0, limit=10)
    payload = events[0].payload
    assert isinstance(payload, TaskCreatedEventPayload)
    assert payload.entry_step_id == "gather"
    with pytest.raises(PydanticValidationError):
        payload.entry_step_id = "hacked-step"
    assert runtime.events_after(run.run_id, 0, limit=10)[0].payload is not payload


def test_payload_schema_validates_nested_arrays_enums_and_extra_values() -> None:
    schema = TaskPayloadSchema(
        {
            "type": "object",
            "properties": {
                "mode": {"enum": ["fast", "slow"]},
                "tags": {
                    "type": "array",
                    "items": {"type": "string", "minLength": 1},
                },
                "nested": {
                    "type": "object",
                    "properties": {"n": {"type": "number", "minimum": 0}},
                    "required": ["n"],
                    "additionalProperties": False,
                },
                "extra": {
                    "type": "object",
                    "additionalProperties": {"type": "integer"},
                },
            },
            "required": ["mode"],
            "additionalProperties": False,
        },
        closed_object=True,
    )
    assert schema.validate({"mode": "fast"}, where="payload") == {"mode": "fast"}
    assert schema.validate(
        {
            "mode": "slow",
            "tags": ["one", "two"],
            "nested": {"n": 1},
            "extra": {"count": 2},
        },
        where="payload",
    ) == {
        "mode": "slow",
        "tags": ["one", "two"],
        "nested": {"n": 1},
        "extra": {"count": 2},
    }
    for invalid in (
        {"mode": "other"},
        {"mode": "fast", "unknown": 1},
        {"mode": "fast", "tags": [""]},
        {"mode": "fast", "nested": {"n": -1}},
        {"mode": "fast", "extra": {"count": "two"}},
    ):
        with pytest.raises(ValidationError):
            schema.validate(invalid, where="payload")


def test_version_catalog_lifecycle_and_hot_update() -> None:
    t = T0 - timedelta(days=1)
    v1 = make_version(1, created_at=t, title="v1")
    v2 = make_version(2, created_at=t + timedelta(minutes=10), title="v2")
    catalog = InMemoryTaskSpaceCatalog()
    catalog.add(v1)
    catalog.add(v2)

    with pytest.raises(TaskSpaceVersionConflict):
        catalog.add(make_version(1, created_at=t, title="duplicate"))
    monotonic = InMemoryTaskSpaceCatalog()
    monotonic.add(make_version(1, created_at=t, title="one"))
    monotonic.add(make_version(3, created_at=t + timedelta(minutes=1), title="three"))
    with pytest.raises(TaskSpaceVersionConflict):
        monotonic.add(make_version(2, created_at=t + timedelta(minutes=2), title="two"))
    with pytest.raises(TaskSpaceVersionConflict):
        catalog.transition("agent-1", 1, TaskSpaceStatus.ACTIVE, at=t)

    validated = catalog.transition("agent-1", 1, TaskSpaceStatus.VALIDATED, at=t)
    assert validated.status is TaskSpaceStatus.VALIDATED
    active_v1 = catalog.transition(
        "agent-1", 1, TaskSpaceStatus.ACTIVE, at=t + timedelta(seconds=5)
    )
    assert active_v1.status is TaskSpaceStatus.ACTIVE
    assert active_v1.activated_at == t + timedelta(seconds=5)
    assert catalog.active("agent-1").version == 1

    catalog.transition("agent-1", 2, TaskSpaceStatus.VALIDATED, at=t + timedelta(minutes=10))
    catalog.transition("agent-1", 2, TaskSpaceStatus.ACTIVE, at=t + timedelta(minutes=11))
    deprecated = catalog.get("agent-1", 1)
    assert deprecated is not None
    assert deprecated.status is TaskSpaceStatus.DEPRECATED
    assert deprecated.deprecated_at == t + timedelta(minutes=11)
    assert deprecated.content_hash == v1.content_hash
    assert deprecated.accepts_new_runs is False
    assert deprecated.accepts_progress is True
    assert catalog.active("agent-1").version == 2
    assert [item.version for item in catalog.versions("agent-1")] == [1, 2]

    with pytest.raises(TaskSpaceVersionConflict):
        catalog.transition("agent-1", 1, TaskSpaceStatus.ACTIVE, at=t + timedelta(minutes=12))

    catalog.transition("agent-1", 2, TaskSpaceStatus.RETIRED, at=t + timedelta(minutes=13))
    assert catalog.active("agent-1") is None
    catalog.transition("agent-1", 1, TaskSpaceStatus.RETIRED, at=t + timedelta(minutes=14))
    assert catalog.get("agent-1", 1).accepts_progress is False

    runtime = TaskSpaceRuntime(
        agent_id="agent-1",
        catalog=catalog,
        store=InMemoryTaskRunStore(),
        clock=FixedClock(instant=T0),
    )
    with pytest.raises(TaskSpaceVersionUnavailable):
        runtime.open(TaskOpenRequest(task_type_id="change", subject="alice"))


def test_old_runs_stay_bound_to_their_version_after_hot_update() -> None:
    t = T0 - timedelta(days=1)
    v1 = make_version(1, created_at=t, title="v1")
    catalog = activated_catalog(v1)
    runtime, _, old_run = open_run(catalog)

    v2 = make_version(
        2,
        created_at=t + timedelta(minutes=10),
        title="v2",
        parameter_name="target",
    )
    catalog.add(v2)
    catalog.transition("agent-1", 2, TaskSpaceStatus.VALIDATED, at=t + timedelta(minutes=10))
    catalog.transition("agent-1", 2, TaskSpaceStatus.ACTIVE, at=t + timedelta(minutes=11))

    old_run = runtime.start(old_run.run_id, expected_revision=0)
    old_run = runtime.refine(
        old_run.run_id, {"repo": "acme/other", "count": 2}, expected_revision=1
    )
    assert old_run.space_version == 1
    assert old_run.parameters == {"repo": "acme/other", "count": 2}

    new_run = runtime.open(
        TaskOpenRequest(
            task_type_id="change",
            subject="alice",
            parameters={"target": "acme/new"},
        )
    )
    assert new_run.space_version == 2
    assert new_run.content_hash == v2.content_hash
    with pytest.raises(ValidationError):
        runtime.open(
            TaskOpenRequest(
                task_type_id="change",
                subject="alice",
                parameters={"repo": "acme/old-shape"},
            )
        )

    old_version = catalog.get("agent-1", 1)
    new_version = catalog.get("agent-1", 2)
    assert old_version is not None and new_version is not None
    registry, _ = sample_registry()
    old_gate = TaskToolGate(old_version, registry)
    new_gate = TaskToolGate(new_version, registry)
    assert old_gate.check(
        old_run,
        tool_name="search",
        user_scopes=frozenset({"repo:read"}),
        now=T0,
    ).allowed
    assert new_gate.check(
        old_run,
        tool_name="search",
        user_scopes=frozenset({"repo:read"}),
        now=T0,
    ).refused


def test_parameter_refinement_is_closed_and_never_widens_the_task() -> None:
    runtime, _, run = open_run()
    refined = runtime.refine(
        run.run_id,
        {"repo": "acme/next", "count": 3},
        expected_revision=0,
    )
    assert refined.parameters == {"repo": "acme/next", "count": 3}
    assert refined.revision == 1

    with pytest.raises(ValidationError):
        runtime.refine(run.run_id, {"extra": True}, expected_revision=1)
    with pytest.raises(ValidationError):
        runtime.refine(run.run_id, {"count": 0}, expected_revision=1)
    with pytest.raises(ValidationError):
        runtime.refine(run.run_id, {"repo": ""}, expected_revision=1)
    unchanged = runtime.get(run.run_id)
    assert unchanged.parameters == {"repo": "acme/next", "count": 3}
    assert unchanged.revision == 1

    run = runtime.start(run.run_id, expected_revision=1)
    run = runtime.cancel(run.run_id, expected_revision=run.revision, reason="stop")
    with pytest.raises(TaskRunStateConflict):
        runtime.refine(run.run_id, {"repo": "acme/late"}, expected_revision=run.revision)


def test_tool_gate_enforces_system_user_and_task_intersection() -> None:
    catalog = activated_catalog()
    version = catalog.get("agent-1", 1)
    assert version is not None
    runtime, _, run = open_run(catalog)
    run = runtime.start(run.run_id, expected_revision=0)
    registry, authorizer = sample_registry()
    gate = TaskToolGate(version, registry)

    decision = gate.check(
        run,
        tool_name="search",
        user_scopes=frozenset({"repo:read", "repo:write", "other"}),
        now=T0,
    )
    assert decision.allowed
    assert decision.effective_scopes == ("repo:read", "repo:write")
    assert authorizer.last_scopes == frozenset({"repo:read", "repo:write"})

    assert (
        gate.check(
            run,
            tool_name="lookup",
            user_scopes=frozenset({"repo:read"}),
            now=T0,
        ).reason
        == "tool is not allowed by the task type"
    )

    ghost_version = make_version(
        1,
        allowed_tools=("search", "ghost"),
        created_at=T0 - timedelta(days=1),
    )
    ghost_catalog = activated_catalog(ghost_version)
    ghost_runtime, _, ghost_run = open_run(ghost_catalog)
    ghost_run = ghost_runtime.start(ghost_run.run_id, expected_revision=0)
    ghost_active = ghost_catalog.get("agent-1", 1)
    assert ghost_active is not None
    ghost_gate = TaskToolGate(ghost_active, registry)
    assert (
        ghost_gate.check(
            ghost_run,
            tool_name="ghost",
            user_scopes=frozenset({"repo:read"}),
            now=T0,
        ).reason
        == "tool is not declared in the tool registry"
    )

    assert (
        gate.check(
            run,
            tool_name="search",
            user_scopes=frozenset({"repo:write"}),
            now=T0,
        ).reason
        == "user lacks the tool's required scope"
    )

    extra_registry, _ = sample_registry(extra="extra")
    extra_gate = TaskToolGate(version, extra_registry)
    assert extra_gate.check(
        run,
        tool_name="search",
        user_scopes=frozenset({"repo:read", "extra"}),
        now=T0,
    ).refused

    denied_registry, _ = sample_registry(denied=("alice",))
    denied_gate = TaskToolGate(version, denied_registry)
    assert denied_gate.check(
        run,
        tool_name="search",
        user_scopes=frozenset({"repo:read"}),
        now=T0,
    ).refused

    narrow_version = make_version(
        1, allowed_scopes=("repo:write",), created_at=T0 - timedelta(days=1)
    )
    narrow_catalog = activated_catalog(narrow_version)
    narrow_runtime, _, narrow_run = open_run(narrow_catalog)
    narrow_run = narrow_runtime.start(narrow_run.run_id, expected_revision=0)
    narrow_active = narrow_catalog.get("agent-1", 1)
    assert narrow_active is not None
    narrow_gate = TaskToolGate(narrow_active, registry)
    assert (
        narrow_gate.check(
            narrow_run,
            tool_name="search",
            user_scopes=frozenset({"repo:read", "repo:write"}),
            now=T0,
        ).reason
        == "tool scope is not allowed by the task type"
    )

    pending_runtime, _, pending_run = open_run()
    assert (
        gate.check(
            pending_run,
            tool_name="search",
            user_scopes=frozenset({"repo:read"}),
            now=T0,
        ).reason
        == "task run state pending does not accept tool calls"
    )
    assert (
        gate.check(
            run,
            tool_name="search",
            user_scopes=frozenset({"repo:read"}),
            now=T0 + timedelta(hours=2),
        ).reason
        == "task run has expired"
    )

    exhausted = make_version(1, max_tool_calls=0, created_at=T0 - timedelta(days=1))
    exhausted_catalog = activated_catalog(exhausted)
    exhausted_runtime, _, exhausted_run = open_run(exhausted_catalog)
    exhausted_run = exhausted_runtime.start(exhausted_run.run_id, expected_revision=0)
    exhausted_active = exhausted_catalog.get("agent-1", 1)
    assert exhausted_active is not None
    exhausted_gate = TaskToolGate(exhausted_active, registry)
    assert (
        exhausted_gate.check(
            exhausted_run,
            tool_name="search",
            user_scopes=frozenset({"repo:read"}),
            now=T0,
        ).reason
        == "task tool-call limit is exhausted"
    )


def test_workflow_progression_completion_failure_and_pause() -> None:
    runtime, _, run = open_run()
    run = runtime.start(run.run_id, expected_revision=0)
    wait = TaskWait(kind=TaskWaitKind.CLARIFICATION, reason="need choice")
    run = runtime.wait_for_input(run.run_id, expected_revision=1, wait=wait)
    assert run.state is TaskRunState.WAITING_INPUT
    assert run.wait == wait
    run = runtime.resume(run.run_id, expected_revision=2)
    assert run.state is TaskRunState.RUNNING
    assert run.wait is None
    run = runtime.record_tool_call(run.run_id, tool_name="search", expected_revision=3)
    assert run.tool_calls == 1
    run = runtime.record_step(
        run.run_id,
        completion=TaskStepCompletion(
            step_id="gather",
            condition=TaskTransitionCondition.COMPLETED,
        ),
        expected_revision=4,
    )
    assert run.current_step_id == "apply"
    assert run.steps_completed == 1
    with pytest.raises(ValidationError):
        runtime.record_step(
            run.run_id,
            completion=TaskStepCompletion(
                step_id="apply",
                condition=TaskTransitionCondition.COMPLETED,
                output={"ok": "not-a-bool"},
            ),
            expected_revision=5,
        )
    completed = runtime.record_step(
        run.run_id,
        completion=TaskStepCompletion(
            step_id="apply",
            condition=TaskTransitionCondition.COMPLETED,
            output={"ok": True},
        ),
        expected_revision=5,
    )
    assert completed.state is TaskRunState.COMPLETED
    assert completed.output == {"ok": True}
    assert completed.current_step_id is None
    assert completed.finished_at is not None
    events = runtime.events_after(run.run_id, 0, limit=50)
    assert [event.seq for event in events] == list(range(1, len(events) + 1))
    assert [event.kind for event in events] == [
        TaskEventKind.CREATED,
        TaskEventKind.STARTED,
        TaskEventKind.WAITING_INPUT,
        TaskEventKind.RESUMED,
        TaskEventKind.TOOL_CALL_RECORDED,
        TaskEventKind.STEP_RECORDED,
        TaskEventKind.STEP_RECORDED,
        TaskEventKind.COMPLETED,
    ]
    assert [event.seq for event in runtime.events_after(run.run_id, 6, limit=10)] == [7, 8]

    failed_runtime, _, failed_run = open_run()
    failed_run = failed_runtime.start(failed_run.run_id, expected_revision=0)
    failed_run = failed_runtime.record_step(
        failed_run.run_id,
        completion=TaskStepCompletion(
            step_id="gather",
            condition=TaskTransitionCondition.FAILED,
        ),
        expected_revision=1,
    )
    assert failed_run.state is TaskRunState.FAILED
    assert failed_run.failure
    with pytest.raises(TaskRunStateConflict):
        failed_runtime.cancel(
            failed_run.run_id, expected_revision=failed_run.revision, reason="noop"
        )


def test_run_limits_expiry_and_agent_isolation() -> None:
    limited_catalog = activated_catalog(make_version(1, max_tool_calls=1, max_steps=1))
    runtime, _, run = open_run(limited_catalog)
    run = runtime.start(run.run_id, expected_revision=0)
    run = runtime.record_tool_call(run.run_id, tool_name="search", expected_revision=1)
    with pytest.raises(TaskLimitExceeded):
        runtime.record_tool_call(run.run_id, tool_name="search", expected_revision=2)
    run = runtime.record_step(
        run.run_id,
        completion=TaskStepCompletion(
            step_id="gather",
            condition=TaskTransitionCondition.COMPLETED,
        ),
        expected_revision=2,
    )
    with pytest.raises(TaskLimitExceeded):
        runtime.record_step(
            run.run_id,
            completion=TaskStepCompletion(
                step_id="apply",
                condition=TaskTransitionCondition.COMPLETED,
                output={"ok": True},
            ),
            expected_revision=3,
        )

    clock = MutableClock(T0)
    expiry_runtime, _, pending = open_run(clock=clock)
    pending = expiry_runtime.start(pending.run_id, expected_revision=0)
    clock.instant = T0 + timedelta(hours=2)
    with pytest.raises(TaskRunExpired):
        expiry_runtime.wait_for_input(
            pending.run_id,
            expected_revision=pending.revision,
            wait=TaskWait(kind=TaskWaitKind.CLARIFICATION, reason="late"),
        )

    expire_catalog = activated_catalog()
    expire_runtime, expire_store, overdue = open_run(expire_catalog)
    expired = expire_runtime.expire(now=T0 + timedelta(hours=2))
    assert [item.run_id for item in expired] == [overdue.run_id]
    assert expired[0].state is TaskRunState.EXPIRED
    assert expired[0].finished_at == T0 + timedelta(hours=2)
    events = expire_runtime.events_after(overdue.run_id, 0, limit=10)
    assert events[-1].seq == 2
    assert events[-1].kind is TaskEventKind.EXPIRED
    assert expire_runtime.expire(now=T0 + timedelta(hours=3)) == ()

    other_runtime = TaskSpaceRuntime(
        agent_id="agent-2",
        catalog=expire_catalog,
        store=expire_store,
        clock=FixedClock(instant=T0),
    )
    with pytest.raises(ValidationError):
        other_runtime.get(overdue.run_id)


def test_revision_cas_immutable_binding_and_pause_cancel_rules() -> None:
    runtime, store, run = open_run()
    started = runtime.start(run.run_id, expected_revision=0)
    assert started.revision == 1
    with pytest.raises(TaskRunConflict):
        runtime.start(run.run_id, expected_revision=0)
    with pytest.raises(TaskRunConflict):
        runtime.wait_for_input(
            run.run_id,
            expected_revision=99,
            wait=TaskWait(kind=TaskWaitKind.CLARIFICATION, reason="stale"),
        )
    with pytest.raises(TaskRunStateConflict):
        runtime.resume(started.run_id, expected_revision=started.revision)

    mutated = TaskRun.model_validate(
        {
            **started.model_dump(),
            "subject": "intruder",
            "permissions": {**started.permissions.model_dump(), "subject": "intruder"},
        }
    )
    with pytest.raises(ValidationError):
        store.commit(TaskRunCommit(run=mutated, expected_revision=started.revision, events=()))

    waiting = runtime.wait_for_input(
        run.run_id,
        expected_revision=1,
        wait=TaskWait(kind=TaskWaitKind.CLARIFICATION, reason="pause"),
    )
    with pytest.raises(TaskRunStateConflict):
        runtime.wait_for_input(
            run.run_id,
            expected_revision=2,
            wait=TaskWait(kind=TaskWaitKind.CLARIFICATION, reason="again"),
        )
    cancelled = runtime.cancel(
        waiting.run_id, expected_revision=waiting.revision, reason="user abort"
    )
    assert cancelled.state is TaskRunState.CANCELLED
    with pytest.raises(TaskRunStateConflict):
        runtime.resume(waiting.run_id, expected_revision=cancelled.revision)
    with pytest.raises(ValidationError):
        runtime.events_after(run.run_id, -1, limit=10)
    with pytest.raises(ValidationError):
        runtime.events_after(run.run_id, 0, limit=0)


@pytest.mark.asyncio
async def test_async_runtime_adapters_follow_the_same_rules() -> None:
    v1 = make_version(1)
    catalog = AsyncInMemoryTaskSpaceCatalog()
    await catalog.add(v1)
    at = v1.created_at
    await catalog.transition("agent-1", 1, TaskSpaceStatus.VALIDATED, at=at)
    await catalog.transition("agent-1", 1, TaskSpaceStatus.ACTIVE, at=at + timedelta(seconds=1))
    store = AsyncInMemoryTaskRunStore()
    runtime = AsyncTaskSpaceRuntime(
        agent_id="agent-1",
        catalog=catalog,
        store=store,
        clock=FixedClock(instant=T0),
    )
    run = await runtime.open(
        TaskOpenRequest(
            task_type_id="change",
            subject="alice",
            parameters={"repo": "acme/app"},
            user_scopes=("repo:read", "repo:write"),
            template_id="tpl-change",
            prepared_ref="prepared-async-1",
        )
    )
    assert run.template_id == "tpl-change"
    assert run.manifest.prepared_ref == "prepared-async-1"
    results = await asyncio.gather(
        runtime.start(run.run_id, expected_revision=0),
        runtime.start(run.run_id, expected_revision=0),
        return_exceptions=True,
    )
    succeeded = [item for item in results if isinstance(item, TaskRun)]
    conflicts = [item for item in results if isinstance(item, TaskRunConflict)]
    assert len(succeeded) == 1 and len(conflicts) == 1
    current = succeeded[0]
    current = await runtime.refine(current.run_id, {"count": 2}, expected_revision=current.revision)
    current = await runtime.record_step(
        current.run_id,
        completion=TaskStepCompletion(
            step_id="gather",
            condition=TaskTransitionCondition.COMPLETED,
            usage=TaskModelUsage(model_id="demo-model", requests=1, prompt_tokens=10),
        ),
        expected_revision=current.revision,
    )
    current = await runtime.record_step(
        current.run_id,
        completion=TaskStepCompletion(
            step_id="apply",
            condition=TaskTransitionCondition.COMPLETED,
            output={"ok": True},
            artifacts=(
                TaskArtifactRef(
                    name="report",
                    media_type="text/plain",
                    content_hash="a" * 64,
                    size_bytes=3,
                    storage_key="artifacts/report.txt",
                    step_id="apply",
                    created_at=T0,
                ),
            ),
        ),
        expected_revision=current.revision,
    )
    assert current.state is TaskRunState.COMPLETED
    assert [artifact.name for artifact in current.artifacts] == ["report"]
    records = await runtime.step_records(current.run_id)
    assert [record.sequence for record in records] == [1, 2]
    assert records[0].usage is not None and records[0].usage.total_tokens == 10
    assert records[1].artifacts[0].name == "report"
    events = await runtime.events_after(current.run_id, 0, limit=20)
    assert [event.seq for event in events] == list(range(1, len(events) + 1))
    assert events[-1].kind is TaskEventKind.COMPLETED
    assert await runtime.expire(now=T0 + timedelta(hours=2)) == ()

    v2 = make_version(2, created_at=at + timedelta(minutes=10), title="v2")
    await catalog.add(v2)
    await catalog.transition("agent-1", 2, TaskSpaceStatus.VALIDATED, at=at + timedelta(minutes=10))
    await catalog.transition("agent-1", 2, TaskSpaceStatus.ACTIVE, at=at + timedelta(minutes=11))
    assert (await catalog.active("agent-1")).version == 2
    assert (await catalog.get("agent-1", 1)).status is TaskSpaceStatus.DEPRECATED
    assert len(await catalog.versions("agent-1")) == 2


def test_intake_clarification_validation_and_run_binding() -> None:
    catalog = activated_catalog()
    version = catalog.get("agent-1", 1)
    assert version is not None
    intake = TaskIntake.start(
        agent_id="agent-1",
        subject="alice",
        prompt="please change acme/app",
        created_at=T0,
        session_ref="session-1",
    )
    assert intake.status is TaskIntakeStatus.COLLECTING
    assert intake.session_ref == "session-1"
    with pytest.raises(ValidationError):
        intake.answer("too early", at=T0)
    intake = intake.ask("which repository?", at=T0)
    assert isinstance(intake.clarifications[0], TaskClarificationTurn)
    assert intake.clarifications[0].pending
    with pytest.raises(ValidationError):
        intake.ask("again?", at=T0)
    intake = intake.answer("acme/app", at=T0 + timedelta(seconds=1))
    assert intake.clarifications[0].answer == "acme/app"
    assert intake.clarifications[0].answered_at == T0 + timedelta(seconds=1)
    with pytest.raises(ValidationError):
        intake.answer("second", at=T0 + timedelta(seconds=2))

    not_ready = TaskCandidate(
        task_type_id="change",
        missing=("repo",),
        questions=("which repository?",),
    )
    assert not not_ready.ready
    with pytest.raises(ValidationError):
        intake.submit(not_ready, version=version, at=T0 + timedelta(seconds=3))
    with pytest.raises(ValidationError):
        intake.submit(
            TaskCandidate(task_type_id="change", parameters={"count": 2}),
            version=version,
            at=T0 + timedelta(seconds=3),
        )
    with pytest.raises(TaskTypeNotDeclared):
        intake.submit(
            TaskCandidate(task_type_id="unknown", parameters={"repo": "acme/app"}),
            version=version,
            at=T0 + timedelta(seconds=3),
        )
    draft_version = make_version(9, created_at=T0 - timedelta(days=1))
    with pytest.raises(TaskSpaceVersionUnavailable):
        intake.submit(
            TaskCandidate(task_type_id="change", parameters={"repo": "acme/app"}),
            version=draft_version,
            at=T0 + timedelta(seconds=3),
        )

    candidate = TaskCandidate(task_type_id="change", parameters={"repo": "acme/app"})
    ready = intake.submit(candidate, version=version, at=T0 + timedelta(seconds=3))
    assert ready.status is TaskIntakeStatus.READY
    assert ready.parameters == {"repo": "acme/app"}
    assert ready.space_version == 1
    assert ready.content_hash == version.content_hash
    assert ready.task_type_id == "change"
    assert ready.candidate == candidate
    assert TaskIntake.from_json(json.loads(json.dumps(ready.to_json()))) == ready

    request = TaskOpenRequest.from_intake(ready, user_scopes=("repo:read",))
    assert request.expected_version == 1
    assert request.user_scopes == ("repo:read",)

    runtime, _, run = open_run(catalog, parameters=None)
    opened = runtime.open(request)
    attached = ready.attach_run(opened, at=T0 + timedelta(seconds=4))
    assert attached.status is TaskIntakeStatus.OPENED
    assert attached.run_id == opened.run_id
    with pytest.raises(ValidationError):
        attached.attach_run(opened, at=T0 + timedelta(seconds=5))
    with pytest.raises(ValidationError):
        attached.abandon(at=T0 + timedelta(seconds=5))

    abandoned = ready.abandon(at=T0 + timedelta(seconds=5))
    assert abandoned.status is TaskIntakeStatus.ABANDONED
    with pytest.raises(ValidationError):
        abandoned.attach_run(opened, at=T0 + timedelta(seconds=6))

    hot = activated_catalog()
    hot.add(make_version(2, created_at=T0 - timedelta(hours=1), title="v2"))
    hot.transition("agent-1", 2, TaskSpaceStatus.VALIDATED, at=T0 - timedelta(minutes=10))
    hot.transition("agent-1", 2, TaskSpaceStatus.ACTIVE, at=T0 - timedelta(minutes=5))
    stale_runtime = TaskSpaceRuntime(
        agent_id="agent-1",
        catalog=hot,
        store=InMemoryTaskRunStore(),
        clock=FixedClock(instant=T0),
    )
    with pytest.raises(TaskSpaceVersionUnavailable):
        stale_runtime.open(TaskOpenRequest.from_intake(ready))


def test_permission_snapshot_lifetime_typed_wait_and_live_scope_intersection() -> None:
    catalog = activated_catalog()
    version = catalog.get("agent-1", 1)
    assert version is not None
    clock = MutableClock(T0)
    runtime, _, run = open_run(catalog, clock=clock, permission_ttl_seconds=10)
    assert run.permissions.subject == "alice"
    assert run.permissions.captured_at == T0
    assert run.permissions.expires_at == T0 + timedelta(seconds=10)
    assert run.permissions.scopes == ("other", "repo:read", "repo:write")
    run = runtime.start(run.run_id, expected_revision=0)
    registry, _ = sample_registry()
    gate = TaskToolGate(version, registry)

    assert gate.check(run, tool_name="search", now=T0).effective_scopes == (
        "repo:read",
        "repo:write",
    )
    narrowed = gate.check(
        run,
        tool_name="search",
        user_scopes=frozenset({"repo:write"}),
        now=T0,
    )
    assert narrowed.refused
    assert narrowed.reason == "user lacks the tool's required scope"
    wider = gate.check(
        run,
        tool_name="search",
        user_scopes=frozenset({"repo:read", "extra"}),
        now=T0,
    )
    assert wider.effective_scopes == ("repo:read",)
    expired_snapshot = gate.check(run, tool_name="search", now=T0 + timedelta(seconds=10))
    assert expired_snapshot.reason == "task permission snapshot has expired"

    with pytest.raises(PydanticValidationError):
        TaskWait(kind=TaskWaitKind.HUMAN_TASK)
    human_wait = TaskWait(
        kind=TaskWaitKind.HUMAN_TASK,
        reason="approve change",
        ref_id="user-task-1",
        deadline=T0 + timedelta(minutes=5),
        required_fields=("decision",),
    )
    with pytest.raises(ValidationError):
        runtime.wait_for_input(
            run.run_id,
            expected_revision=1,
            wait=TaskWait(
                kind=TaskWaitKind.CLARIFICATION,
                deadline=T0 + timedelta(hours=2),
            ),
        )
    waiting = runtime.wait_for_input(run.run_id, expected_revision=1, wait=human_wait)
    assert waiting.wait == human_wait
    events = runtime.events_after(run.run_id, 0, limit=10)
    payload = events[-1].payload
    assert isinstance(payload, TaskWaitingInputEventPayload)
    assert payload.wait == human_wait
    cancelled = runtime.cancel(waiting.run_id, expected_revision=waiting.revision, reason="abort")
    assert cancelled.wait is None


def test_llm_human_steps_records_and_artifacts() -> None:
    workflow = TaskWorkflow(
        entry_step_id="draft",
        steps=(
            TaskStepSpec(step_id="draft", kind=TaskStepKind.LLM, ref_id="change-draft"),
            TaskStepSpec(step_id="approve", kind=TaskStepKind.HUMAN, ref_id="change-approval"),
            TaskStepSpec(step_id="apply", kind=TaskStepKind.ACTION, ref_id="apply_change"),
        ),
        transitions=(
            TaskTransition(
                from_step_id="draft",
                condition=TaskTransitionCondition.COMPLETED,
                to_step_id="approve",
            ),
            TaskTransition(
                from_step_id="approve",
                condition=TaskTransitionCondition.COMPLETED,
                to_step_id="apply",
            ),
        ),
    )
    base_type = sample_definition().task_types[0]
    task_type = TaskTypeSpec.model_validate({**base_type.model_dump(), "workflow": workflow})
    definition = TaskSpaceDefinition(agent_id="agent-1", title="demo", task_types=(task_type,))
    version = TaskSpaceVersion(
        agent_id="agent-1",
        version=1,
        definition=definition,
        created_at=T0 - timedelta(days=1),
    )
    catalog = activated_catalog(version)
    runtime, store, run = open_run(catalog)
    run = runtime.start(run.run_id, expected_revision=0)

    usage = TaskModelUsage(
        model_id="demo-model",
        requests=1,
        prompt_tokens=5,
        completion_tokens=7,
    )
    invocation = TaskToolInvocation(
        tool_name="search",
        allowed=True,
        arguments_digest="a" * 64,
    )
    draft_artifact = TaskArtifactRef(
        name="report",
        media_type="text/plain",
        content_hash="b" * 64,
        size_bytes=3,
        storage_key="artifacts/report.txt",
        step_id="draft",
        created_at=T0,
    )
    run = runtime.record_step(
        run.run_id,
        completion=TaskStepCompletion(
            step_id="draft",
            condition=TaskTransitionCondition.COMPLETED,
            attempt=1,
            inputs={"prompt": "change acme/app"},
            tool_calls=(invocation,),
            usage=usage,
            artifacts=(draft_artifact,),
            started_at=T0,
        ),
        expected_revision=1,
    )
    assert run.current_step_id == "approve"
    duplicate = TaskStepRecordDraft(
        step_id="draft",
        kind=TaskStepKind.LLM,
        ref_id="change-draft",
        attempt=1,
        status=TaskStepStatus.COMPLETED,
        started_at=T0,
        finished_at=T0,
    )
    with pytest.raises(TaskStepAttemptConflict):
        store.commit(
            TaskRunCommit(run=run, expected_revision=run.revision, step_records=(duplicate,))
        )

    with pytest.raises(ValidationError):
        runtime.record_step(
            run.run_id,
            completion=TaskStepCompletion(
                step_id="approve",
                condition=TaskTransitionCondition.COMPLETED,
            ),
            expected_revision=run.revision,
        )
    with pytest.raises(PydanticValidationError):
        TaskStepRecordDraft(
            step_id="draft",
            kind=TaskStepKind.LLM,
            ref_id="change-draft",
            status=TaskStepStatus.COMPLETED,
            human_task_id="user-task-wrong-step",
            started_at=T0,
            finished_at=T0,
        )
    run = runtime.record_step(
        run.run_id,
        completion=TaskStepCompletion(
            step_id="approve",
            condition=TaskTransitionCondition.COMPLETED,
            human_task_id="user-task-1",
            inputs={"decision": "approved"},
        ),
        expected_revision=run.revision,
    )
    assert run.current_step_id == "apply"
    artifact = TaskArtifactRef(
        name="final-report",
        media_type="text/plain",
        content_hash="d" * 64,
        size_bytes=3,
        storage_key="artifacts/final.txt",
        step_id="apply",
        created_at=T0,
    )
    with pytest.raises(ValidationError):
        runtime.record_step(
            run.run_id,
            completion=TaskStepCompletion(
                step_id="apply",
                condition=TaskTransitionCondition.COMPLETED,
                output={"ok": True},
                artifacts=(
                    TaskArtifactRef(
                        name="report",
                        media_type="text/plain",
                        content_hash="c" * 64,
                        size_bytes=4,
                        storage_key="artifacts/second.txt",
                        step_id="apply",
                        created_at=T0,
                    ),
                ),
            ),
            expected_revision=run.revision,
        )
    with pytest.raises(PydanticValidationError):
        TaskStepCompletion(
            step_id="apply",
            condition=TaskTransitionCondition.COMPLETED,
            artifacts=(artifact, artifact.model_copy(update={"storage_key": "other"})),
        )
    completed = runtime.record_step(
        run.run_id,
        completion=TaskStepCompletion(
            step_id="apply",
            condition=TaskTransitionCondition.COMPLETED,
            output={"ok": True},
            artifacts=(artifact,),
        ),
        expected_revision=run.revision,
    )
    assert completed.state is TaskRunState.COMPLETED
    assert completed.artifacts == (draft_artifact, artifact)
    records = runtime.step_records(completed.run_id)
    assert [record.sequence for record in records] == [1, 2, 3]
    assert [record.kind for record in records] == [
        TaskStepKind.LLM,
        TaskStepKind.HUMAN,
        TaskStepKind.ACTION,
    ]
    assert [record.status for record in records] == [
        TaskStepStatus.COMPLETED,
        TaskStepStatus.COMPLETED,
        TaskStepStatus.COMPLETED,
    ]
    assert records[0].usage == usage
    assert records[0].tool_calls == (invocation,)
    assert records[0].artifacts == (draft_artifact,)
    assert records[1].human_task_id == "user-task-1"
    assert records[2].artifacts == (artifact,)
    assert [
        record.sequence
        for record in runtime.step_records(completed.run_id, after_sequence=1, limit=1)
    ] == [2]
    with pytest.raises(ValidationError):
        runtime.step_records(completed.run_id, after_sequence=-1)
    with pytest.raises(ValidationError):
        runtime.step_records(completed.run_id, limit=0)


def test_typed_event_payloads_and_payload_kind_matching() -> None:
    runtime, _, run = open_run()
    run = runtime.start(run.run_id, expected_revision=0)
    run = runtime.refine(run.run_id, {"count": 2}, expected_revision=1)
    run = runtime.record_tool_call(run.run_id, tool_name="search", expected_revision=2)
    run = runtime.record_step(
        run.run_id,
        completion=TaskStepCompletion(
            step_id="gather",
            condition=TaskTransitionCondition.COMPLETED,
        ),
        expected_revision=3,
    )
    run = runtime.record_step(
        run.run_id,
        completion=TaskStepCompletion(
            step_id="apply",
            condition=TaskTransitionCondition.COMPLETED,
            output={"ok": True},
        ),
        expected_revision=4,
    )
    events = runtime.events_after(run.run_id, 0, limit=50)
    assert isinstance(events[0].payload, TaskCreatedEventPayload)
    tool_event = next(event for event in events if event.kind is TaskEventKind.TOOL_CALL_RECORDED)
    assert isinstance(tool_event.payload, TaskToolCallRecordedEventPayload)
    assert tool_event.payload.tool_name == "search"
    step_events = [event for event in events if event.kind is TaskEventKind.STEP_RECORDED]
    assert all(isinstance(event.payload, TaskStepRecordedEventPayload) for event in step_events)
    assert step_events[0].payload.next_step_id == "apply"
    for event in events:
        assert TaskEvent.from_json(json.loads(json.dumps(event.to_json()))) == event

    with pytest.raises(PydanticValidationError):
        TaskEventDraft(
            kind=TaskEventKind.STARTED,
            at=T0,
            payload=TaskToolCallRecordedEventPayload(tool_name="search"),
        )


@pytest.mark.asyncio
async def test_async_intake_wait_and_step_records() -> None:
    v1 = make_version(1)
    catalog = AsyncInMemoryTaskSpaceCatalog()
    await catalog.add(v1)
    at = v1.created_at
    await catalog.transition("agent-1", 1, TaskSpaceStatus.VALIDATED, at=at)
    await catalog.transition("agent-1", 1, TaskSpaceStatus.ACTIVE, at=at + timedelta(seconds=1))
    runtime = AsyncTaskSpaceRuntime(
        agent_id="agent-1",
        catalog=catalog,
        store=AsyncInMemoryTaskRunStore(),
        clock=FixedClock(instant=T0),
    )
    active = await catalog.get("agent-1", 1)
    assert active is not None
    intake = TaskIntake.start(
        agent_id="agent-1",
        subject="alice",
        prompt="please change acme/app",
        created_at=T0,
    )
    ready = intake.submit(
        TaskCandidate(task_type_id="change", parameters={"repo": "acme/app"}),
        version=active,
        at=T0,
    )
    run = await runtime.open(TaskOpenRequest.from_intake(ready, user_scopes=("repo:read",)))
    ready = ready.attach_run(run, at=T0)
    assert ready.run_id == run.run_id
    run = await runtime.start(run.run_id, expected_revision=0)
    wait = TaskWait(kind=TaskWaitKind.CLARIFICATION, reason="which branch?")
    run = await runtime.wait_for_input(run.run_id, expected_revision=1, wait=wait)
    assert run.wait == wait
    run = await runtime.resume(run.run_id, expected_revision=2)
    run = await runtime.record_tool_call(run.run_id, tool_name="search", expected_revision=3)
    run = await runtime.record_step(
        run.run_id,
        completion=TaskStepCompletion(
            step_id="gather",
            condition=TaskTransitionCondition.COMPLETED,
            attempt=1,
        ),
        expected_revision=4,
    )
    run = await runtime.record_step(
        run.run_id,
        completion=TaskStepCompletion(
            step_id="apply",
            condition=TaskTransitionCondition.COMPLETED,
            output={"ok": True},
        ),
        expected_revision=5,
    )
    assert run.state is TaskRunState.COMPLETED
    records = await runtime.step_records(run.run_id)
    assert [record.sequence for record in records] == [1, 2]
    events = await runtime.events_after(run.run_id, 0, limit=20)
    assert [event.seq for event in events] == list(range(1, len(events) + 1))
    assert isinstance(events[2].payload, TaskWaitingInputEventPayload)


def test_task_type_declares_catalog_version_and_variable_slots() -> None:
    slotted = sample_definition(
        catalog_version="nlq-2027-01",
        variable_slots=("repo", "count"),
    ).task_types[0]
    assert slotted.catalog_version == "nlq-2027-01"
    assert slotted.variable_slots == ("repo", "count")
    assert slotted.declared_overrides({"count": 3, "repo": "acme/app"}) == {
        "count": 3,
        "repo": "acme/app",
    }
    assert slotted.declared_overrides({}) == {}
    with pytest.raises(ValidationError):
        slotted.declared_overrides({"label": "prod"})

    base = slotted.model_dump()
    for broken in (
        {**base, "variable_slots": ("repo", "ghost")},
        {**base, "variable_slots": ("repo", "repo")},
        {**base, "variable_slots": (" ",)},
        {**base, "catalog_version": "   "},
    ):
        with pytest.raises(PydanticValidationError):
            TaskTypeSpec.model_validate(broken)

    plain = sample_definition().task_types[0]
    assert plain.catalog_version == ""
    assert plain.variable_slots == ()
    with pytest.raises(ValidationError):
        plain.declared_overrides({"repo": "acme/app"})
    assert (
        sample_definition().content_hash
        != sample_definition(variable_slots=("repo", "count")).content_hash
    )


def test_intake_applies_overrides_only_to_declared_variable_slots() -> None:
    catalog = activated_catalog(make_version(1, variable_slots=("repo", "count")))
    version = catalog.get("agent-1", 1)
    assert version is not None
    task_type = version.definition.task_types[0]
    assert task_type.variable_slots == ("repo", "count")

    intake = TaskIntake.start(
        agent_id="agent-1",
        subject="alice",
        prompt="reuse the published change template for acme/app",
        created_at=T0,
    )
    candidate = TaskCandidate(
        task_type_id="change",
        parameters={"repo": "acme/app"},
        template_id="tpl-change",
        prepared_ref="prepared-7",
        overrides={"count": 3},
    )
    ready = intake.submit(candidate, version=version, at=T0)
    assert ready.parameters == {"repo": "acme/app", "count": 3}
    assert ready.template_id == "tpl-change"
    assert ready.prepared_ref == "prepared-7"
    assert ready.overrides == {"count": 3}
    assert ready.candidate == candidate

    with pytest.raises(ValidationError):
        intake.submit(
            TaskCandidate(
                task_type_id="change",
                parameters={"repo": "acme/app"},
                overrides={"label": "prod"},
            ),
            version=version,
            at=T0,
        )
    assert intake.status is TaskIntakeStatus.COLLECTING
    for invalid in ({"count": [1, 2]}, {"count": {"value": 1}}):
        with pytest.raises(PydanticValidationError):
            TaskCandidate(task_type_id="change", overrides=invalid)

    # The pinned template fields stay put once the intake is ready.
    with pytest.raises(PydanticValidationError):
        ready.template_id = "tpl-other"
    with pytest.raises(PydanticValidationError):
        ready.overrides = {"count": 9}

    with pytest.raises(ValidationError):
        TaskOpenRequest.from_intake(ready)
    request = TaskOpenRequest.from_intake(ready, task_type=task_type, user_scopes=("repo:read",))
    assert request.template_id == "tpl-change"
    assert request.prepared_ref == "prepared-7"
    assert request.parameters == {"repo": "acme/app", "count": 3}
    assert request.expected_version == 1
    with pytest.raises(ValidationError):
        TaskOpenRequest.from_intake(ready, task_type=sample_definition().task_types[0])
    other_type = TaskTypeSpec.model_validate({**task_type.model_dump(), "task_type_id": "other"})
    with pytest.raises(ValidationError):
        TaskOpenRequest.from_intake(ready, task_type=other_type)

    store = InMemoryTaskRunStore()
    runtime = TaskSpaceRuntime(
        agent_id="agent-1",
        catalog=catalog,
        store=store,
        clock=FixedClock(instant=T0),
    )
    opened = runtime.open(request)
    assert opened.template_id == "tpl-change"
    assert opened.prepared_ref == "prepared-7"
    assert opened.manifest.prepared_ref == "prepared-7"
    assert opened.parameters == {"repo": "acme/app", "count": 3}
    attached = ready.attach_run(opened, at=T0)
    assert attached.status is TaskIntakeStatus.OPENED
    assert attached.run_id == opened.run_id

    drifted = runtime.open(
        TaskOpenRequest(
            task_type_id="change",
            subject="alice",
            parameters={"repo": "acme/app", "count": 3},
            prepared_ref="prepared-8",
        )
    )
    with pytest.raises(ValidationError):
        ready.attach_run(drifted, at=T0)


def test_run_pins_template_binding_and_refuses_later_changes() -> None:
    catalog = activated_catalog()
    store = InMemoryTaskRunStore()
    runtime = TaskSpaceRuntime(
        agent_id="agent-1",
        catalog=catalog,
        store=store,
        clock=FixedClock(instant=T0),
    )
    run = runtime.open(
        TaskOpenRequest(
            task_type_id="change",
            subject="alice",
            parameters={"repo": "acme/app"},
            template_id="tpl-change",
            prepared_ref="prepared-7",
            template_hash="tpl-hash-1",
            prepared_reused=True,
        )
    )
    assert run.template_id == "tpl-change"
    assert run.prepared_ref == "prepared-7"
    assert run.manifest.prepared_ref == "prepared-7"
    assert run.manifest.template_hash == "tpl-hash-1"
    assert run.manifest.prepared_reused is True
    assert TaskRun.from_json(json.loads(json.dumps(run.to_json()))) == run

    started = runtime.start(run.run_id, expected_revision=0)
    hashed = TaskRun.model_validate(
        {
            **started.model_dump(),
            "content_hash": "b" * 64,
            "manifest": {**started.manifest.model_dump(), "content_hash": "b" * 64},
        }
    )
    with pytest.raises(ValidationError):
        store.commit(TaskRunCommit(run=hashed, expected_revision=started.revision))

    # A template change is refused exactly like a hash change.
    retemplated = TaskRun.model_validate({**started.model_dump(), "template_id": "tpl-other"})
    with pytest.raises(ValidationError):
        store.commit(TaskRunCommit(run=retemplated, expected_revision=started.revision))

    with pytest.raises(PydanticValidationError):
        TaskRun.model_validate({**started.model_dump(), "prepared_ref": "prepared-8"})
    reprepared = TaskRun.model_validate(
        {
            **started.model_dump(),
            "prepared_ref": "prepared-8",
            "manifest": {**started.manifest.model_dump(), "prepared_ref": "prepared-8"},
        }
    )
    with pytest.raises(ValidationError):
        store.commit(TaskRunCommit(run=reprepared, expected_revision=started.revision))

    kept = store.get(run.run_id)
    assert kept is not None and kept.revision == started.revision
    assert kept.template_id == "tpl-change"
    assert kept.prepared_ref == "prepared-7"
    assert kept.manifest.template_hash == "tpl-hash-1"


def test_run_annotations_round_trip_and_stay_immutable() -> None:
    """The application's own fields survive every hop and never move."""
    catalog = activated_catalog()
    store = InMemoryTaskRunStore()
    runtime = TaskSpaceRuntime(
        agent_id="agent-1",
        catalog=catalog,
        store=store,
        clock=FixedClock(instant=T0),
    )
    annotations = TaskRunAnnotations(
        values={"project": "nlq", "attempt": 2, "dry_run": False, "note": None}
    )
    run = runtime.open(
        TaskOpenRequest(
            task_type_id="change",
            subject="alice",
            parameters={"repo": "acme/app"},
            annotations=annotations,
        )
    )
    assert run.annotations == annotations
    assert run.annotations.values["project"] == "nlq"
    assert TaskRun.from_json(json.loads(json.dumps(run.to_json()))) == run
    stored = store.get(run.run_id)
    assert stored is not None and stored.annotations == annotations
    assert TaskRunAnnotations.from_text(annotations.as_text()) == annotations

    started = runtime.start(run.run_id, expected_revision=0)
    assert started.annotations == annotations
    assert started.model_dump()["annotations"] == stored.model_dump()["annotations"]

    # A run written before the container existed reads as the empty default.
    legacy = TaskRun.model_validate(
        {key: value for key, value in started.model_dump().items() if key != "annotations"}
    )
    assert legacy.annotations == TaskRunAnnotations()

    # Annotations are part of the immutable binding: a changed container is
    # refused exactly like a changed hash or template.
    changed = TaskRun.model_validate(
        {
            **started.model_dump(),
            "annotations": {"values": {**annotations.values, "project": "other"}},
        }
    )
    with pytest.raises(ValidationError) as refusal:
        store.commit(TaskRunCommit(run=changed, expected_revision=started.revision))
    assert "annotations" in str(refusal.value)

    with pytest.raises(PydanticValidationError):
        changed = TaskRun.model_validate({**started.model_dump(), "annotations": {"values": []}})
    kept = store.get(run.run_id)
    assert kept is not None and kept.annotations == annotations


def test_run_annotations_bounds_are_enforced_by_the_model() -> None:
    assert TaskRunAnnotations().values == {}
    assert TaskRunAnnotations(values={"a.b:c-d_1": "x"}).values == {"a.b:c-d_1": "x"}
    for invalid in (
        {f"k{index}": index for index in range(MAX_RUN_ANNOTATIONS + 1)},
        {"": "empty key"},
        {"bad key": "space is not allowed"},
        {"1number": 1},
        {"x" * 65: "too long a key"},
        {"émoji": "not ascii"},
        {"nested": [1, 2]},
        {"mapping": {"a": 1}},
        {"tuple": (1,)},
        {"object": object()},
        {"long": "x" * (MAX_ANNOTATION_VALUE_LENGTH + 1)},
        {"infinity": float("inf")},
        {"nan": float("nan")},
        {"huge": 10**MAX_ANNOTATION_INTEGER_DIGITS},
    ):
        with pytest.raises(PydanticValidationError):
            TaskRunAnnotations(values=invalid)

    # The whole-container bound is the canonical text, not the sum of parts.
    wide = {f"k{index}": "z" * 900 for index in range(MAX_RUN_ANNOTATIONS)}
    assert (
        len(json.dumps(wide, sort_keys=True, separators=(",", ":")).encode("utf-8"))
        > MAX_RUN_ANNOTATIONS_BYTES
    )
    with pytest.raises(PydanticValidationError):
        TaskRunAnnotations(values=wide)

    with pytest.raises(ValidationError):
        TaskRunAnnotations.from_text("{not json")
    with pytest.raises(ValidationError):
        TaskRunAnnotations.from_text("[1, 2]")
    assert TaskRunAnnotations.from_text("") == TaskRunAnnotations()
    assert TaskRunAnnotations.from_text("  ") == TaskRunAnnotations()


def test_annotations_flow_through_intake_into_the_opened_run() -> None:
    """The intake pins the application fields and the run must agree."""
    catalog = activated_catalog()
    version = catalog.get("agent-1", 1)
    assert version is not None
    annotations = TaskRunAnnotations(values={"project": "nlq", "source": "acme"})
    intake = TaskIntake.start(
        agent_id="agent-1",
        subject="alice",
        prompt="change acme/app",
        created_at=T0,
        annotations=annotations,
    )
    ready = intake.submit(
        TaskCandidate(task_type_id="change", parameters={"repo": "acme/app"}),
        version=version,
        at=T0,
    )
    assert ready.annotations == annotations
    request = TaskOpenRequest.from_intake(ready, user_scopes=("repo:read",))
    assert request.annotations == annotations
    store = InMemoryTaskRunStore()
    runtime = TaskSpaceRuntime(
        agent_id="agent-1",
        catalog=catalog,
        store=store,
        clock=FixedClock(instant=T0),
    )
    opened = runtime.open(request)
    assert opened.annotations == annotations
    assert ready.attach_run(opened, at=T0).run_id == opened.run_id

    drifted = runtime.open(
        TaskOpenRequest(
            task_type_id="change",
            subject="alice",
            parameters={"repo": "acme/app"},
            annotations=TaskRunAnnotations(values={"project": "other"}),
        )
    )
    with pytest.raises(ValidationError):
        ready.attach_run(drifted, at=T0)

    plain = TaskIntake.start(
        agent_id="agent-1", subject="alice", prompt="change acme/app", created_at=T0
    )
    assert plain.annotations == TaskRunAnnotations()
    overridden = TaskOpenRequest.from_intake(
        plain.submit(
            TaskCandidate(task_type_id="change", parameters={"repo": "acme/app"}),
            version=version,
            at=T0,
        ),
        user_scopes=("repo:read",),
        annotations=annotations,
    )
    assert overridden.annotations == annotations


def test_a_note_event_is_ordered_contiguous_and_bounded() -> None:
    """A neutral fact is an event, keeps its place in the stream and moves nothing."""
    runtime, store, run = open_run()
    assert run.state is TaskRunState.PENDING
    run = runtime.start(run.run_id, expected_revision=0)
    run = runtime.note(
        run.run_id,
        code="outcome_late",
        message="the statement answered after cancellation",
        expected_revision=run.revision,
    )
    assert run.state is TaskRunState.RUNNING
    assert run.current_step_id == "gather"
    assert run.steps_completed == 0 and run.tool_calls == 0
    run = runtime.note(run.run_id, code="first.pass", expected_revision=run.revision)

    events = runtime.events_after(run.run_id, 0, limit=50)
    assert [event.seq for event in events] == list(range(1, len(events) + 1))
    assert [event.kind for event in events] == [
        TaskEventKind.CREATED,
        TaskEventKind.STARTED,
        TaskEventKind.NOTE,
        TaskEventKind.NOTE,
    ]
    notes = [event for event in events if event.kind is TaskEventKind.NOTE]
    assert all(isinstance(event.payload, TaskNoteEventPayload) for event in notes)
    assert notes[0].payload.code == "outcome_late"
    assert notes[0].payload.message == "the statement answered after cancellation"
    assert notes[1].payload.message == ""
    resumed = runtime.events_after(run.run_id, 3, limit=50)
    assert [event.kind for event in resumed] == [TaskEventKind.NOTE]

    with pytest.raises(PydanticValidationError):
        TaskNoteEventPayload(code="Bad Code")
    with pytest.raises(PydanticValidationError):
        TaskNoteEventPayload(code="ok", message="x" * (MAX_NOTE_MESSAGE_LENGTH + 1))
    with pytest.raises(PydanticValidationError):
        TaskNoteEventPayload(code="ok", message="   ")
    with pytest.raises(PydanticValidationError):
        TaskEventDraft(
            kind=TaskEventKind.NOTE,
            at=T0,
            payload=TaskStartedEventPayload(),
        )

    cancelled = runtime.cancel(run.run_id, expected_revision=run.revision, reason="stop")
    assert cancelled.state is TaskRunState.CANCELLED
    with pytest.raises(TaskRunStateConflict):
        runtime.note(
            cancelled.run_id,
            code="outcome_late",
            expected_revision=cancelled.revision,
        )


@pytest.mark.asyncio
async def test_async_note_keeps_the_same_order_and_contiguity() -> None:
    v1 = make_version(1)
    catalog = AsyncInMemoryTaskSpaceCatalog()
    await catalog.add(v1)
    at = v1.created_at
    await catalog.transition("agent-1", 1, TaskSpaceStatus.VALIDATED, at=at)
    await catalog.transition("agent-1", 1, TaskSpaceStatus.ACTIVE, at=at + timedelta(seconds=1))
    store = AsyncInMemoryTaskRunStore()
    runtime = AsyncTaskSpaceRuntime(
        agent_id="agent-1", catalog=catalog, store=store, clock=FixedClock(instant=T0)
    )
    run = await runtime.open(
        TaskOpenRequest(task_type_id="change", subject="alice", parameters={"repo": "acme/app"})
    )
    run = await runtime.start(run.run_id, expected_revision=0)
    run = await runtime.note(run.run_id, code="late_outcome", expected_revision=run.revision)
    events = await runtime.events_after(run.run_id, 0, limit=10)
    assert [event.seq for event in events] == [1, 2, 3]
    assert events[-1].kind is TaskEventKind.NOTE
    assert isinstance(events[-1].payload, TaskNoteEventPayload)
    assert events[-1].payload.code == "late_outcome"


def test_the_machine_binds_by_the_explicit_triple() -> None:
    """A deployment with no published catalog binds the run by its three values."""
    runtime, store, run = open_run()
    binding = TaskSpaceBinding.of_run(run)
    assert (binding.agent_id, binding.version, binding.content_hash) == (
        "agent-1",
        1,
        run.content_hash,
    )
    assert TaskSpaceBinding.from_version(make_version(1)) == binding

    advance = TaskSpaceMachine.start(run, binding, now=T0)
    assert advance.run.state is TaskRunState.RUNNING
    committed = store.commit(
        TaskRunCommit(run=advance.run, expected_revision=run.revision, events=advance.events)
    )
    note = TaskSpaceMachine.note(committed, binding, code="triple", now=T0)
    committed = store.commit(
        TaskRunCommit(run=note.run, expected_revision=committed.revision, events=note.events)
    )
    cancelled = TaskSpaceMachine.cancel(committed, binding, reason="done", now=T0)
    assert cancelled.run.state is TaskRunState.CANCELLED

    # Each mismatching component is refused with the binding error.
    for broken in (
        {**binding.model_dump(), "agent_id": "agent-2"},
        {**binding.model_dump(), "version": 2},
        {**binding.model_dump(), "content_hash": "b" * 64},
    ):
        refused = TaskSpaceBinding.model_validate(broken)
        with pytest.raises(TaskSpaceVersionUnavailable):
            TaskSpaceMachine.start(run, refused, now=T0)

    # A published release carries a lifecycle status; the bare triple does not.
    draft = make_version(1)
    assert draft.content_hash == run.content_hash
    assert not draft.accepts_progress
    with pytest.raises(TaskSpaceVersionUnavailable):
        TaskSpaceMachine.start(run, draft, now=T0)
    assert TaskSpaceMachine.start(run, TaskSpaceBinding.from_version(draft), now=T0).run.state is (
        TaskRunState.RUNNING
    )

    with pytest.raises(ValidationError):
        TaskSpaceMachine.ensure_binding(run, "agent-1")
    with pytest.raises(PydanticValidationError):
        TaskSpaceBinding(agent_id="agent-1", version=0, content_hash="a" * 64)
    with pytest.raises(PydanticValidationError):
        TaskSpaceBinding(agent_id="agent-1", version=1, content_hash="not a digest")
