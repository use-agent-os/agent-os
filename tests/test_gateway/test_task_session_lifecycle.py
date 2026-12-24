from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import MagicMock

import pytest

from agentos.gateway.boot import TaskRuntimeStreamError, _make_task_session_lifecycle_listener
from agentos.gateway.routing import RouteEnvelope, SourceKind
from agentos.gateway.session_events import build_sessions_changed_payload
from agentos.gateway.session_lifecycle import (
    TaskLifecycleEvent,
    apply_task_lifecycle_to_session,
    session_status_for_task_status,
)
from agentos.gateway.task_runtime import TaskRuntime
from agentos.session.models import (
    AgentTaskRecord,
    AgentTaskStatus,
    SessionNode,
    SessionStatus,
)


def _make_envelope(session_key: str = "agent-1::sess-1") -> RouteEnvelope:
    return RouteEnvelope(
        source_kind=SourceKind.WEB,
        source_name="test",
        agent_id="agent-1",
        session_key=session_key,
        input_provenance={"kind": "test"},
        metadata={},
    )


def _make_task_storage() -> Any:
    storage = MagicMock()
    task_db: dict[str, AgentTaskRecord] = {}

    async def create(record: AgentTaskRecord) -> None:
        task_db[record.task_id] = record

    async def update(task_id: str, **kwargs: Any) -> None:
        rec = task_db.get(task_id)
        if rec is None:
            return
        for key, value in kwargs.items():
            if hasattr(rec, key):
                object.__setattr__(rec, key, value)

    async def get(task_id: str) -> AgentTaskRecord | None:
        return task_db.get(task_id)

    storage.create_agent_task = create
    storage.update_agent_task = update
    storage.get_agent_task = get
    return storage


class _SessionManager:
    def __init__(self, node: SessionNode) -> None:
        self.node = node
        self.finish_calls: list[tuple[str, str]] = []
        self.update_calls: list[tuple[str, dict[str, Any]]] = []

    async def get_session(self, session_key: str) -> SessionNode | None:
        if session_key == self.node.session_key:
            return self.node
        return None

    async def update(self, session_key: str, **fields: Any) -> SessionNode:
        if session_key != self.node.session_key:
            raise KeyError(session_key)
        self.update_calls.append((session_key, dict(fields)))
        for key, value in fields.items():
            if hasattr(self.node, key):
                setattr(self.node, key, value)
        return self.node

    async def finish(self, session_key: str, status: str = SessionStatus.DONE) -> SessionNode:
        if session_key != self.node.session_key:
            raise KeyError(session_key)
        self.finish_calls.append((session_key, status))
        self.node.status = status
        self.node.ended_at = 2000
        self.node.runtime_ms = 1000
        return self.node


def _make_session(
    session_key: str = "agent-1::sess-1",
    *,
    status: str = SessionStatus.RUNNING,
) -> SessionNode:
    return SessionNode(
        session_key=session_key,
        session_id="session-id",
        agent_id="agent-1",
        created_at=1000,
        updated_at=1000,
        started_at=1000,
        status=status,
    )


def test_sessions_changed_payload_has_shared_schema_fields() -> None:
    assert build_sessions_changed_payload("agent:main:test", "turn_complete") == {
        "schema_version": 1,
        "key": "agent:main:test",
        "reason": "turn_complete",
        "run_status": "idle",
    }


def _make_runtime(
    turn_handler: Callable[..., Awaitable[Any]],
    *,
    session_manager: _SessionManager,
    events: list[tuple[str, str, dict[str, Any]]],
) -> TaskRuntime:
    async def _emit(session_key: str, event_name: str, payload: dict[str, Any]) -> None:
        events.append((session_key, event_name, payload))

    return TaskRuntime(
        storage=_make_task_storage(),
        turn_handler=turn_handler,
        event_emitter=_emit,
        lifecycle_listener=_make_task_session_lifecycle_listener(
            session_manager=session_manager,
            event_emitter=_emit,
        ),
    )


@pytest.mark.asyncio
async def test_task_timeout_terminalizes_running_session_and_broadcasts_change() -> None:
    session = _make_session()
    manager = _SessionManager(session)
    events: list[tuple[str, str, dict[str, Any]]] = []

    async def _timeout_handler(_run: Any) -> None:
        raise TimeoutError("Gateway task timeout: Stream idle for more than 180.0s")

    runtime = _make_runtime(_timeout_handler, session_manager=manager, events=events)
    handle = await runtime.enqueue(_make_envelope(), "hello")

    record = await runtime.wait(handle.task_id, timeout=2.0)

    assert record.status == "timeout"
    assert session.status == SessionStatus.TIMEOUT
    # The handler raised without a stream terminal, so the runtime publishes
    # the run's one terminal frame -- after persisting, before ``task.*``.
    assert [event_name for _, event_name, _ in events] == [
        "task.queued",
        "task.running",
        "session.event.error",
        "task.timeout",
        "sessions.changed",
    ]
    assert events[2] == (
        session.session_key,
        "session.event.error",
        {
            "run_id": handle.task_id,
            "task_id": handle.task_id,
            "terminal_reason": "timeout",
            "state": "error",
            "code": "TimeoutError",
            "message": "The task timed out before it could finish.",
            "terminal_message": "The task timed out before it could finish.",
        },
    )
    assert events[0] == (
        session.session_key,
        "task.queued",
        {
            "task_id": handle.task_id,
            "session_key": session.session_key,
            "queue_depth": 1,
            "queue_position": 1,
        },
    )
    assert events[1] == (
        session.session_key,
        "task.running",
        {"task_id": handle.task_id, "session_key": session.session_key},
    )
    assert events[3] == (
        session.session_key,
        "task.timeout",
        {
            "task_id": handle.task_id,
            "session_key": session.session_key,
            "terminal_reason": "timeout",
            "terminal_message": "The task timed out before it could finish.",
        },
    )
    assert events[-1] == (
        session.session_key,
        "sessions.changed",
        {
            "schema_version": 1,
            "key": session.session_key,
            "reason": "task_terminal",
            "status": "timeout",
            "run_status": "timeout",
            "last_task": {
                "task_id": handle.task_id,
                "status": "timeout",
                "terminal_reason": "timeout",
                "terminal_message": "The task timed out before it could finish.",
            },
        },
    )
    assert manager.finish_calls == []
    assert manager.update_calls[0][1]["status"] == SessionStatus.TIMEOUT
    assert manager.update_calls[0][1]["ended_at"] > 0
    assert manager.update_calls[0][1]["runtime_ms"] >= 0


@pytest.mark.asyncio
async def test_a_vetoed_turn_reports_a_blocked_run_with_the_hooks_reason() -> None:
    reason = "The daily spend limit is reached."
    session = _make_session()
    manager = _SessionManager(session)
    events: list[tuple[str, str, dict[str, Any]]] = []

    async def _vetoed_handler(_run: Any) -> None:
        # A stream error that names the veto only by its code (older callers).
        raise TaskRuntimeStreamError(reason, code="request_vetoed", terminal_reason="error")

    runtime = _make_runtime(_vetoed_handler, session_manager=manager, events=events)
    handle = await runtime.enqueue(_make_envelope(), "hello")

    record = await runtime.wait(handle.task_id, timeout=2.0)

    assert record.status == AgentTaskStatus.BLOCKED
    assert record.terminal_reason == "request_vetoed"
    assert [event_name for _, event_name, _ in events] == [
        "task.queued",
        "task.running",
        "session.event.error",
        "task.blocked",
        "sessions.changed",
    ]
    # The run's owed terminal frame: an error frame every client already ends on.
    assert events[2][2] == {
        "run_id": handle.task_id,
        "task_id": handle.task_id,
        "terminal_reason": "request_vetoed",
        "state": "error",
        "code": "request_vetoed",
        "message": reason,
        "terminal_message": reason,
    }
    assert events[3][2] == {
        "task_id": handle.task_id,
        "session_key": session.session_key,
        "terminal_reason": "request_vetoed",
        "terminal_message": reason,
    }
    changed = events[-1][2]
    assert changed["run_status"] == "blocked"
    assert changed["last_task"] == {
        "task_id": handle.task_id,
        "status": "blocked",
        "terminal_reason": "request_vetoed",
        "terminal_message": reason,
    }
    assert session.status == SessionStatus.FAILED


def test_task_terminal_status_mapping_matches_session_lifecycle() -> None:
    assert session_status_for_task_status(AgentTaskStatus.SUCCEEDED) == SessionStatus.DONE
    assert session_status_for_task_status(AgentTaskStatus.FAILED) == SessionStatus.FAILED
    assert session_status_for_task_status(AgentTaskStatus.CANCELLED) == SessionStatus.KILLED
    assert session_status_for_task_status(AgentTaskStatus.TIMEOUT) == SessionStatus.TIMEOUT
    assert session_status_for_task_status(AgentTaskStatus.ABANDONED) == SessionStatus.FAILED
    # The session row has no state of its own for a refused turn.
    assert session_status_for_task_status(AgentTaskStatus.BLOCKED) == SessionStatus.FAILED
    assert session_status_for_task_status(AgentTaskStatus.RUNNING) is None


@pytest.mark.asyncio
async def test_terminal_lifecycle_is_idempotent_for_already_terminal_session() -> None:
    session = _make_session(status=SessionStatus.TIMEOUT)
    manager = _SessionManager(session)

    changed = await apply_task_lifecycle_to_session(
        TaskLifecycleEvent(
            phase="terminal",
            session_key=session.session_key,
            task_id="task-1",
            task_status=AgentTaskStatus.TIMEOUT,
            run_kind="default",
            terminal_reason="timeout",
        ),
        session_manager=manager,
    )

    assert changed is False
    assert manager.finish_calls == []
    assert session.status == SessionStatus.TIMEOUT


@pytest.mark.asyncio
async def test_boot_lifecycle_listener_leaves_child_rows_but_publishes_run_state() -> None:
    session = _make_session()
    manager = _SessionManager(session)
    events: list[tuple[str, str, dict[str, Any]]] = []

    async def _emit(session_key: str, event_name: str, payload: dict[str, Any]) -> None:
        events.append((session_key, event_name, payload))

    listener = _make_task_session_lifecycle_listener(
        session_manager=manager,
        event_emitter=_emit,
    )

    await listener(
        TaskLifecycleEvent(
            phase="terminal",
            session_key=session.session_key,
            task_id="task-1",
            task_status=AgentTaskStatus.TIMEOUT,
            run_kind="subagent",
            terminal_reason="timeout",
        )
    )

    # The subagent announce owns the child row; the listener leaves it alone...
    assert manager.finish_calls == []
    assert manager.update_calls == []
    assert session.status == SessionStatus.RUNNING
    # ...but clients still learn the child run ended.
    assert events == [
        (
            session.session_key,
            "sessions.changed",
            {
                "schema_version": 1,
                "key": session.session_key,
                "reason": "task_terminal",
                "run_status": "timeout",
                "run_kind": "subagent",
                "last_task": {
                    "task_id": "task-1",
                    "status": "timeout",
                    "terminal_reason": "timeout",
                    "terminal_message": "The task timed out before it could finish.",
                },
            },
        )
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("run_kind", ["subagent", "acp"])
async def test_child_run_cancel_publishes_cancelled_run_status(run_kind: str) -> None:
    """A cancelled child run reaches clients as ``run_status: cancelled``.

    The listener used to return early for child runs, so a coding-harness
    child stopped with its parent kept reading "Working".
    """
    events: list[tuple[str, str, dict[str, Any]]] = []
    child_key = "agent:main:acp:child-1"
    manager = _SessionManager(_make_session(child_key))
    release = asyncio.Event()

    async def _blocked_handler(_run: Any) -> None:
        await release.wait()

    runtime = _make_runtime(_blocked_handler, session_manager=manager, events=events)
    envelope = RouteEnvelope(
        source_kind=SourceKind.SYSTEM,
        source_name="test",
        agent_id="main",
        session_key=child_key,
        input_provenance={"kind": "test"},
        metadata={"parent_session_key": "agent:main:main"},
    )
    handle = await runtime.enqueue(envelope, "work", run_kind=run_kind)
    for _ in range(50):
        if any(name == "task.running" for _, name, _ in events):
            break
        await asyncio.sleep(0.01)

    await runtime.cancel(session_key=child_key, source="test", reason="test")
    await runtime.wait(handle.task_id, timeout=2.0)

    changed = [payload for key, name, payload in events if name == "sessions.changed"]
    assert [payload["run_status"] for payload in changed] == ["running", "cancelled"]
    assert all(payload["key"] == child_key for payload in changed)
    assert changed[-1]["last_task"]["status"] == "cancelled"
    # Exactly one terminal stream frame, and it reads as a stop, not a failure.
    terminals = [
        (name, payload)
        for _, name, payload in events
        if name in ("session.event.done", "session.event.error")
    ]
    assert terminals == [
        (
            "session.event.done",
            {
                "run_id": handle.task_id,
                "task_id": handle.task_id,
                "terminal_reason": "cancelled",
                "state": "aborted",
                "reason": "aborted",
            },
        )
    ]


@pytest.mark.asyncio
async def test_child_terminal_with_followup_does_not_report_a_stop() -> None:
    """A steered child: the replacement turn's ``running`` owns the state."""
    events: list[tuple[str, str, dict[str, Any]]] = []

    async def _emit(session_key: str, event_name: str, payload: dict[str, Any]) -> None:
        events.append((session_key, event_name, payload))

    listener = _make_task_session_lifecycle_listener(
        session_manager=_SessionManager(_make_session()),
        event_emitter=_emit,
    )
    await listener(
        TaskLifecycleEvent(
            phase="terminal",
            session_key="agent:main:acp:child-1",
            task_id="task-1",
            task_status=AgentTaskStatus.CANCELLED,
            run_kind="acp",
            terminal_reason="cancelled",
            has_followup=True,
        )
    )

    assert events == []


@pytest.mark.asyncio
async def test_task_running_reactivates_terminal_session_before_next_turn() -> None:
    session = _make_session(status=SessionStatus.TIMEOUT)
    session.ended_at = 2000
    session.runtime_ms = 1000
    manager = _SessionManager(session)
    events: list[tuple[str, str, dict[str, Any]]] = []

    async def _success_handler(_run: Any) -> None:
        return None

    runtime = _make_runtime(_success_handler, session_manager=manager, events=events)
    handle = await runtime.enqueue(_make_envelope(), "hello again")

    await runtime.wait(handle.task_id, timeout=2.0)

    assert session.status == SessionStatus.DONE
    # The handler finished without streaming a ``done``: the runtime owes it.
    assert [event_name for _, event_name, _ in events] == [
        "task.queued",
        "task.running",
        "sessions.changed",
        "session.event.done",
        "task.succeeded",
        "sessions.changed",
    ]
    assert events[0] == (
        session.session_key,
        "task.queued",
        {
            "task_id": handle.task_id,
            "session_key": session.session_key,
            "queue_depth": 1,
            "queue_position": 1,
        },
    )
    assert events[1] == (
        session.session_key,
        "task.running",
        {"task_id": handle.task_id, "session_key": session.session_key},
    )
    assert events[2] == (
        session.session_key,
        "sessions.changed",
        {
            "schema_version": 1,
            "key": session.session_key,
            "reason": "task_running",
            "run_status": "running",
            "active_task": {"task_id": handle.task_id, "status": "running"},
        },
    )
    assert events[-1] == (
        session.session_key,
        "sessions.changed",
        {
            "schema_version": 1,
            "key": session.session_key,
            "reason": "task_terminal",
            "status": "done",
            "run_status": "idle",
            "last_task": {
                "task_id": handle.task_id,
                "status": "succeeded",
                "terminal_reason": "completed",
            },
        },
    )
    assert events[3] == (
        session.session_key,
        "session.event.done",
        {
            "run_id": handle.task_id,
            "task_id": handle.task_id,
            "terminal_reason": "completed",
            "state": "done",
        },
    )
    assert events[4] == (
        session.session_key,
        "task.succeeded",
        {
            "task_id": handle.task_id,
            "session_key": session.session_key,
            "terminal_reason": "completed",
        },
    )
    assert manager.finish_calls == []
    assert manager.update_calls[0][1]["status"] == SessionStatus.RUNNING
    assert manager.update_calls[0][1]["started_at"] > 0
    assert manager.update_calls[-1][1]["status"] == SessionStatus.DONE


@pytest.mark.asyncio
async def test_task_runtime_persists_agent_task_timestamps_as_epoch_ms() -> None:
    session = _make_session()
    manager = _SessionManager(session)
    events: list[tuple[str, str, dict[str, Any]]] = []
    storage = _make_task_storage()

    async def _success_handler(_run: Any) -> None:
        return None

    async def _emit(session_key: str, event_name: str, payload: dict[str, Any]) -> None:
        events.append((session_key, event_name, payload))

    runtime = TaskRuntime(
        storage=storage,
        turn_handler=_success_handler,
        event_emitter=_emit,
        lifecycle_listener=_make_task_session_lifecycle_listener(
            session_manager=manager,
            event_emitter=_emit,
        ),
    )

    before_ms = int(time.time() * 1000) - 1000
    handle = await runtime.enqueue(_make_envelope(), "hello")
    await runtime.wait(handle.task_id, timeout=2.0)
    after_ms = int(time.time() * 1000) + 1000

    record = await storage.get_agent_task(handle.task_id)

    assert record is not None
    assert record.started_at is not None
    assert record.finished_at is not None
    assert before_ms <= record.started_at <= after_ms
    assert before_ms <= record.finished_at <= after_ms
    assert record.finished_at >= record.started_at


@pytest.mark.asyncio
async def test_an_interrupted_turn_leaves_the_session_to_its_replacement() -> None:
    """Under the interrupt queue mode a second message cancels the first.

    The cancelled turn used to mark the row ``killed`` (and broadcast
    ``cancelled``) while its replacement ran; the replacement's success could
    no longer move the row, so nothing ever said the session finished.
    """
    session = _make_session(status=SessionStatus.DONE)
    manager = _SessionManager(session)
    events: list[tuple[str, str, dict[str, Any]]] = []
    first_started = asyncio.Event()

    async def _handler(run: Any) -> None:
        if run.message == "first":
            first_started.set()
            await asyncio.sleep(30)

    runtime = _make_runtime(_handler, session_manager=manager, events=events)
    first = await runtime.enqueue(_make_envelope(), "first")
    await asyncio.wait_for(first_started.wait(), 2)
    second = await runtime.enqueue(_make_envelope(), "second", mode="interrupt")
    await runtime.wait(first.task_id, timeout=2.0)
    await runtime.wait(second.task_id, timeout=2.0)

    changed = [payload for _, name, payload in events if name == "sessions.changed"]
    assert [p["run_status"] for p in changed] == ["running", "idle"]
    assert changed[-1]["last_task"]["task_id"] == second.task_id
    assert session.status == SessionStatus.DONE


@pytest.mark.asyncio
async def test_a_run_ending_on_an_already_finished_row_is_still_announced() -> None:
    session = _make_session(status=SessionStatus.KILLED)
    manager = _SessionManager(session)
    events: list[tuple[str, str, dict[str, Any]]] = []

    async def _emit(session_key: str, event_name: str, payload: dict[str, Any]) -> None:
        events.append((session_key, event_name, payload))

    listener = _make_task_session_lifecycle_listener(session_manager=manager, event_emitter=_emit)
    await listener(
        TaskLifecycleEvent(
            phase="terminal",
            session_key=session.session_key,
            task_id="task-1",
            task_status=AgentTaskStatus.CANCELLED,
            run_kind="default",
            terminal_reason="cancelled",
        )
    )

    assert manager.update_calls == []
    assert [(name, payload["run_status"]) for _, name, payload in events] == [
        ("sessions.changed", "cancelled")
    ]
    assert "status" not in events[0][2]
