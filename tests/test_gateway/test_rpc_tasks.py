"""``tasks.active`` and ``tasks.changed``: the Task Manager's read and live event.

The rows come from a real ``TaskRuntime`` over a real session store. The
method is the operator's: an agent's connection is refused whichever way the
gateway recognized it, and no row carries a process id, a working directory
or a free-text tool label. ``tasks.changed`` carries reason words only, and
an agent-token connection is not sent it.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest

from agentos import run_kinds
from agentos.acp.manager import AcpSessionManager, _SessionState
from agentos.acp.types import AcpSessionHandle, AcpSessionSpec
from agentos.engine.types import DoneEvent, TextDeltaEvent, ToolResultEvent, ToolUseStartEvent
from agentos.gateway import rpc_acp
from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import AgentBinding
from agentos.gateway.auth import AccessContext
from agentos.gateway.boot import _emit_task_runtime_stream_events
from agentos.gateway.config import GatewayConfig
from agentos.gateway.routing import RouteEnvelope, SourceKind
from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.gateway.rpc.device_classes import device_method_class
from agentos.gateway.task_runtime import TaskRuntime
from agentos.gateway.tasks_broadcast import TASKS_CHANGED, install_tasks_broadcaster
from agentos.gateway.websocket import ConnectionRegistry
from agentos.session.manager import SessionManager
from agentos.session.storage import SessionStorage

MAIN = "agent:main:webchat:owner"
OTHER = "agent:coder:webchat:other"
CHILD = "agent:main:subagent:c1"
HARNESS = "agent:main:acp:aaaa0001"
HOME_PATH = "/home/u/secret-project"
PID = 424242


@pytest.fixture
async def mgr():
    store = SessionStorage(":memory:")
    await store.connect()
    manager = SessionManager(store, inject_time_prefix=False)
    yield manager
    await store.close()


class _Turns:
    """Turn handlers that stream like the gateway's (``_emit_task_runtime_stream_events``).

    A turn streams the events listed for its message in ``events``, one per
    :meth:`advance`, then waits until its message is released and ends.
    """

    def __init__(self) -> None:
        self.started: dict[str, asyncio.Event] = {}
        self.release: dict[str, asyncio.Event] = {}
        self.step: dict[str, asyncio.Event] = {}
        self.stepped: dict[str, asyncio.Event] = {}
        self.events: dict[str, list[Any]] = {}

    def _ev(self, table: dict[str, asyncio.Event], key: str) -> asyncio.Event:
        return table.setdefault(key, asyncio.Event())

    async def _stream(self, message: str) -> AsyncIterator[Any]:
        for event in self.events.get(message, []):
            await self._ev(self.step, message).wait()
            self.step[message] = asyncio.Event()
            yield event
            # Resumed once the event went through the observer, the sink and out.
            self._ev(self.stepped, message).set()
        await self._ev(self.release, message).wait()
        yield DoneEvent(text="done")

    async def __call__(self, run: Any) -> None:
        self._ev(self.started, run.message).set()

        async def _emit(_key: str, _event: str, _payload: Any) -> None:
            return None

        await _emit_task_runtime_stream_events(
            self._stream(run.message),
            run.session_key,
            _emit,
            idle_timeout=None,
            stream_event_sink=run.stream_event_sink,
            stream_observer=run.stream_observer,
            run_id=run.task_id,
            terminal_publications=run.terminal_publications,
        )

    async def advance(self, message: str) -> None:
        """Stream the next event of *message*'s turn and wait until it was handled."""
        self.stepped[message] = asyncio.Event()
        self._ev(self.step, message).set()
        await asyncio.wait_for(self.stepped[message].wait(), timeout=2)


def _envelope(session_key: str, agent_id: str = "main", **metadata: Any) -> RouteEnvelope:
    return RouteEnvelope(
        source_kind=SourceKind.WEB,
        source_name="test",
        agent_id=agent_id,
        session_key=session_key,
        metadata=dict(metadata),
    )


def _runtime(mgr: SessionManager, turns: _Turns, **kwargs: Any) -> TaskRuntime:
    return TaskRuntime(
        storage=mgr.storage, turn_handler=turns, running_heartbeat_interval_s=None, **kwargs
    )


def _operator(mgr: SessionManager, runtime: TaskRuntime | None) -> RpcContext:
    return RpcContext(
        conn_id="console", config=GatewayConfig(), session_manager=mgr, task_runtime=runtime
    )


def _with_access(mgr: SessionManager, runtime: Any, access: AccessContext) -> RpcContext:
    return RpcContext(
        conn_id="c",
        access=access,
        config=GatewayConfig(),
        session_manager=mgr,
        task_runtime=runtime,
    )


def _agent_access(via: str) -> AccessContext:
    return AccessContext(
        surface=ConnectionSurface.CONTROL,
        admitted=True,
        credential_verified=False,
        agent=AgentBinding(via=via, session_key=MAIN, agent_id="main"),
    )


async def _call(ctx: RpcContext, params: dict[str, Any] | None = None) -> Any:
    return await get_dispatcher().dispatch("1", "tasks.active", params or {}, ctx)


async def _rows(ctx: RpcContext, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    res = await _call(ctx, params)
    assert res.ok, res.error
    return res.payload["tasks"]


async def _wait(event: asyncio.Event) -> None:
    await asyncio.wait_for(event.wait(), timeout=2)


async def _finish(runtime: TaskRuntime, turns: _Turns, message: str, task_id: str) -> None:
    turns._ev(turns.release, message).set()
    await runtime.wait(task_id, timeout=2)


# ── What it lists ─────────────────────────────────────────────────────────


async def test_lists_running_queued_and_finished_work_across_sessions(
    mgr: SessionManager,
) -> None:
    await mgr.create(MAIN, agent_id="main", display_name="Release prep")
    await mgr.create(OTHER, agent_id="coder")
    await mgr.create(CHILD, agent_id="main", spawned_by=MAIN, parent_session_key=MAIN)
    turns = _Turns()
    runtime = _runtime(mgr, turns)

    done = await runtime.enqueue(_envelope(OTHER, "coder"), "old", run_kind=run_kinds.SESSION_TURN)
    await _finish(runtime, turns, "old", done.task_id)
    running = await runtime.enqueue(_envelope(MAIN), "work", run_kind=run_kinds.SESSION_TURN)
    queued = await runtime.enqueue(_envelope(MAIN), "next", run_kind=run_kinds.SESSION_TURN)
    child = await runtime.enqueue(
        _envelope(CHILD, parent_session_key=MAIN), "sub", run_kind=run_kinds.SUBAGENT
    )
    await _wait(turns._ev(turns.started, "work"))
    await _wait(turns._ev(turns.started, "sub"))

    ctx = _operator(mgr, runtime)
    live = await _rows(ctx)
    by_id = {row["taskId"]: row for row in live}
    assert set(by_id) == {running.task_id, queued.task_id, child.task_id}
    work = by_id[running.task_id]
    assert work["sessionKey"] == MAIN and work["agentId"] == "main"
    assert work["kind"] == "main" and work["status"] == "running"
    assert work["title"] == "Release prep"
    assert work["startedAt"] >= work["queuedAt"] > 0 and work["finishedAt"] is None
    assert work["cancel"] == "session"
    assert by_id[queued.task_id]["status"] == "queued"
    assert by_id[queued.task_id]["startedAt"] is None
    assert by_id[child.task_id]["kind"] == "subagent"
    assert by_id[child.task_id]["parentSessionKey"] == MAIN
    # Finished work is listed only when asked for, after the live rows.
    assert done.task_id not in by_id

    rows = await _rows(ctx, {"includeRecent": True})
    assert [r["taskId"] for r in rows[: len(live)]] == [r["taskId"] for r in live]
    old = rows[-1]
    assert old["taskId"] == done.task_id and old["status"] == "succeeded"
    assert old["sessionKey"] == OTHER and old["agentId"] == "coder"
    assert old["finishedAt"] >= old["startedAt"] and old["cancel"] is None

    for message, handle in (("work", running), ("next", queued), ("sub", child)):
        await _finish(runtime, turns, message, handle.task_id)
    assert await _rows(ctx) == []


async def test_recent_rows_are_newest_first_and_capped(mgr: SessionManager) -> None:
    await mgr.create(MAIN, agent_id="main")
    turns = _Turns()
    runtime = _runtime(mgr, turns)
    ids = []
    for n in range(4):
        handle = await runtime.enqueue(_envelope(MAIN), f"m{n}", run_kind=run_kinds.SESSION_TURN)
        await _finish(runtime, turns, f"m{n}", handle.task_id)
        ids.append(handle.task_id)
    rows = await _rows(_operator(mgr, runtime), {"includeRecent": True, "recentLimit": 2})
    assert [r["taskId"] for r in rows] == [ids[3], ids[2]]


async def test_the_current_tool_shows_while_a_tool_runs_and_clears_after(
    mgr: SessionManager,
) -> None:
    await mgr.create(MAIN, agent_id="main")
    turns = _Turns()
    turns.events["work"] = [
        ToolUseStartEvent(tool_use_id="t1", tool_name="read_file"),
        ToolResultEvent(tool_use_id="t1", tool_name="read_file", result="ok"),
        # A free-text label (a harness's "Run ...") can carry a command or a path.
        ToolUseStartEvent(tool_use_id="t2", tool_name=f"Run cat {HOME_PATH}/.env"),
        ToolResultEvent(tool_use_id="t2", tool_name="x", result="ok"),
    ]
    seen: list[str] = []

    async def own_sink(event: Any) -> None:
        seen.append(event.kind)

    runtime = _runtime(mgr, turns)
    handle = await runtime.enqueue(
        _envelope(MAIN), "work", run_kind=run_kinds.SESSION_TURN, stream_event_sink=own_sink
    )
    await _wait(turns._ev(turns.started, "work"))
    ctx = _operator(mgr, runtime)

    (row,) = await _rows(ctx)
    assert row["currentTool"] is None and row["toolStartedAt"] is None

    await turns.advance("work")
    (row,) = await _rows(ctx)
    assert row["currentTool"] == "read_file"
    assert row["toolStartedAt"] >= row["startedAt"]

    await turns.advance("work")
    (row,) = await _rows(ctx)
    assert row["currentTool"] is None and row["toolStartedAt"] is None

    await turns.advance("work")
    (row,) = await _rows(ctx)
    assert row["currentTool"] is None  # the label is not a tool name: not kept
    assert HOME_PATH not in json.dumps(row)

    await turns.advance("work")
    await _finish(runtime, turns, "work", handle.task_id)
    # The task's own sink still sees every event.
    assert seen == ["tool_use_start", "tool_result", "tool_use_start", "tool_result", "done"]


async def test_usage_totals_come_from_the_session_row(mgr: SessionManager) -> None:
    await mgr.create(MAIN, agent_id="main", total_tokens=1500, total_cost_usd=0.42)
    await mgr.create(OTHER, agent_id="coder", input_tokens=30, output_tokens=12)
    turns = _Turns()
    runtime = _runtime(mgr, turns)
    a = await runtime.enqueue(_envelope(MAIN), "a", run_kind=run_kinds.SESSION_TURN)
    b = await runtime.enqueue(_envelope(OTHER, "coder"), "b", run_kind=run_kinds.SESSION_TURN)
    await _wait(turns._ev(turns.started, "a"))
    rows = {r["sessionKey"]: r for r in await _rows(_operator(mgr, runtime))}
    assert rows[MAIN]["usage"] == {"totalTokens": 1500, "costUsd": 0.42}
    assert rows[OTHER]["usage"] == {"totalTokens": 42, "costUsd": 0.0}
    await _finish(runtime, turns, "a", a.task_id)
    await _finish(runtime, turns, "b", b.task_id)


async def test_system_runs_are_listed_only_when_asked_for(mgr: SessionManager) -> None:
    await mgr.create(MAIN, agent_id="main")
    await mgr.create(OTHER, agent_id="main")
    await mgr.create(CHILD, agent_id="main")
    turns = _Turns()
    runtime = _runtime(mgr, turns)
    beat = await runtime.enqueue(_envelope(MAIN), "beat", run_kind=run_kinds.HEARTBEAT)
    nudge = await runtime.enqueue(_envelope(OTHER), "nudge", run_kind=run_kinds.MEMORY_NUDGE)
    cron = await runtime.enqueue(_envelope(CHILD), "cron", run_kind=run_kinds.CRON_TURN)
    await _wait(turns._ev(turns.started, "beat"))
    ctx = _operator(mgr, runtime)

    assert [r["kind"] for r in await _rows(ctx)] == ["cron"]
    system = await _rows(ctx, {"kinds": ["heartbeat", "memory"]})
    assert sorted(r["kind"] for r in system) == ["heartbeat", "memory"]
    assert {r["taskId"] for r in system} == {beat.task_id, nudge.task_id}

    for message, handle in (("beat", beat), ("nudge", nudge), ("cron", cron)):
        await _finish(runtime, turns, message, handle.task_id)
    assert [r["kind"] for r in await _rows(ctx, {"includeRecent": True})] == ["cron"]


@pytest.mark.parametrize(
    "params",
    [
        {"kinds": ["bogus"]},
        {"kinds": "main"},
        {"recentLimit": "ten"},
        {"recentLimit": True},
        {"recentLimit": 0},
        {"recentLimit": 201},
    ],
)
async def test_bad_params_are_refused(mgr: SessionManager, params: dict[str, Any]) -> None:
    res = await _call(_operator(mgr, _runtime(mgr, _Turns())), params)
    assert not res.ok


@pytest.mark.parametrize("limit", [0, 201, -5])
async def test_an_out_of_range_recent_limit_is_refused_by_the_handler_too(
    mgr: SessionManager, limit: int
) -> None:
    from agentos.gateway.rpc_tasks import _handle_tasks_active

    with pytest.raises(ValueError):
        await _handle_tasks_active(
            {"includeRecent": True, "recentLimit": limit}, _operator(mgr, None)
        )


async def test_a_gateway_without_a_runtime_lists_nothing(mgr: SessionManager) -> None:
    assert await _rows(_operator(mgr, None), {"includeRecent": True}) == []


# ── Coding-agent harness rows ─────────────────────────────────────────────


@pytest.mark.parametrize(
    ("activity_kind", "shown"),
    [("execute", "execute"), ("secrets.yaml", "other")],
)
async def test_a_harness_row_has_its_activity_and_never_its_process_or_paths(
    mgr: SessionManager, monkeypatch: pytest.MonkeyPatch, activity_kind: str, shown: str
) -> None:
    await mgr.create(
        HARNESS,
        agent_id="main",
        parent_session_key=MAIN,
        origin={"kind": "acp", "agent_id": "claude", "cwd": HOME_PATH, "mode": "persistent"},
    )
    manager = AcpSessionManager(None, session_manager=mgr)
    state = _SessionState(session_key=HARNESS)
    state.spec = AcpSessionSpec(agent_id="claude", cwd=HOME_PATH, env={"API_KEY": "sk-secret"})
    state.handle = AcpSessionHandle(
        record_id="rec-1",
        agent_id="claude",
        cwd=HOME_PATH,
        argv=["claude-code-acp", "--token", "sk-secret"],
        argv_hash="h",
        acp_session_id="sess-1",
        pid=PID,
        status="busy",
    )
    state.activity = f"Run pytest {HOME_PATH}/tests"
    state.activity_kind = activity_kind
    state.turn_tools = {"t1": None, "t2": None}
    state.turn_started_at = state.last_used
    state.active_turn = SimpleNamespace()  # type: ignore[assignment]
    manager._states[HARNESS] = state
    # What the manager itself reports does carry them: the row must drop them.
    described = manager.list_sessions()[0]
    assert described["pid"] == PID and described["cwd"] == HOME_PATH
    monkeypatch.setattr(rpc_acp, "_manager", manager)

    turns = _Turns()
    # The harness labels a read step with the bare file name: identifier-shaped.
    turns.events["go"] = [ToolUseStartEvent(tool_use_id="t1", tool_name="package.json")]
    runtime = _runtime(mgr, turns)
    handle = await runtime.enqueue(
        _envelope(HARNESS, parent_session_key=MAIN), "go", run_kind=run_kinds.ACP
    )
    await _wait(turns._ev(turns.started, "go"))
    await turns.advance("go")
    (row,) = await _rows(_operator(mgr, runtime))

    assert row["kind"] == "acp" and row["cancel"] == "acp"
    assert row["parentSessionKey"] == MAIN
    assert row["currentTool"] is None and row["toolStartedAt"] is not None
    activity = row["acpActivity"]
    assert activity["kind"] == shown and activity["toolCalls"] == 2
    assert activity["live"] is True and activity["agentName"] == "Claude Code"
    assert isinstance(activity["turnElapsedS"], float)
    text = json.dumps(row)
    for leaked in (
        "pid",
        "cwd",
        str(PID),
        HOME_PATH,
        "sk-secret",
        "argv",
        "pytest",
        "package.json",
    ):
        assert leaked not in text, leaked
    await _finish(runtime, turns, "go", handle.task_id)


async def test_a_message_typed_into_a_harness_session_stops_through_acp(
    mgr: SessionManager,
) -> None:
    await mgr.create(HARNESS, agent_id="main", origin={"kind": "acp", "agent_id": "claude"})
    turns = _Turns()
    runtime = _runtime(mgr, turns)
    handle = await runtime.enqueue(_envelope(HARNESS), "hi", run_kind=run_kinds.SESSION_TURN)
    await _wait(turns._ev(turns.started, "hi"))
    (row,) = await _rows(_operator(mgr, runtime))
    assert row["kind"] == "acp" and row["cancel"] == "acp"
    await _finish(runtime, turns, "hi", handle.task_id)


# ── Who may read it ───────────────────────────────────────────────────────


@pytest.mark.parametrize("via", ["token", "process", "window"])
async def test_an_agent_is_refused(mgr: SessionManager, via: str) -> None:
    await mgr.create(MAIN, agent_id="main")
    turns = _Turns()
    runtime = _runtime(mgr, turns)
    handle = await runtime.enqueue(_envelope(MAIN), "work", run_kind=run_kinds.SESSION_TURN)
    await _wait(turns._ev(turns.started, "work"))

    res = await _call(_with_access(mgr, runtime, _agent_access(via)), {"includeRecent": True})

    assert not res.ok
    assert res.error.code == "tasks.operator_required"
    assert handle.task_id not in json.dumps(res.error.details or {})
    await _finish(runtime, turns, "work", handle.task_id)


async def test_the_unbound_loopback_console_is_answered(mgr: SessionManager) -> None:
    await mgr.create(MAIN, agent_id="main")
    turns = _Turns()
    runtime = _runtime(mgr, turns)
    handle = await runtime.enqueue(_envelope(MAIN), "work", run_kind=run_kinds.SESSION_TURN)
    await _wait(turns._ev(turns.started, "work"))
    rows = await _rows(_with_access(mgr, runtime, _agent_access("unbound")))
    assert [r["taskId"] for r in rows] == [handle.task_id]
    await _finish(runtime, turns, "work", handle.task_id)


async def test_a_browser_session_may_read_it(
    mgr: SessionManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.gateway.devices import get_device_registry

    monkeypatch.setattr(get_device_registry(), "standing", lambda device_id: "verified")
    assert device_method_class("tasks.active", "device_session") == "session"
    assert device_method_class("tasks.active", "device") == "session"
    for via in ("device_session", "device"):
        access = AccessContext(
            surface=ConnectionSurface.CONTROL,
            admitted=True,
            credential_verified=True,
            operator_via=via,
            device_id="d1",
        )
        res = await _call(_with_access(mgr, _runtime(mgr, _Turns()), access))
        assert res.ok, (via, res.error)


async def test_a_channel_connection_cannot_call_it(mgr: SessionManager) -> None:
    access = AccessContext(
        surface=ConnectionSurface.CHANNEL, admitted=True, credential_verified=True
    )
    res = await _call(_with_access(mgr, _runtime(mgr, _Turns()), access))
    assert not res.ok


# ── tasks.changed ─────────────────────────────────────────────────────────


class _Conn:
    def __init__(self, conn_id: str, access: AccessContext) -> None:
        self.conn_id = conn_id
        self.access = access
        self.frames: list[tuple[str, Any]] = []

    @property
    def authenticated(self) -> bool:
        return self.access.admitted

    async def send_event(self, event: str, payload: Any = None, meta: Any = None) -> None:
        self.frames.append((event, payload))


def _control(agent: AgentBinding | None = None) -> AccessContext:
    return AccessContext(
        surface=ConnectionSurface.CONTROL, admitted=True, credential_verified=True, agent=agent
    )


async def test_tasks_changed_says_why_and_nothing_else_and_skips_agent_shells(
    mgr: SessionManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.gateway import websocket

    registry = ConnectionRegistry()
    console = _Conn("console", _control(AgentBinding(via="unbound")))
    agent = _Conn("agent", _control(AgentBinding(via="token", session_key=MAIN, agent_id="main")))
    channel = _Conn(
        "channel",
        AccessContext(surface=ConnectionSurface.CHANNEL, admitted=True, credential_verified=True),
    )
    for conn in (console, agent, channel):
        registry.register(conn)  # type: ignore[arg-type]
    monkeypatch.setattr(websocket, "get_registry", lambda: registry)

    await mgr.create(MAIN, agent_id="main")
    turns = _Turns()
    turns.events["work"] = [
        ToolUseStartEvent(tool_use_id="t1", tool_name="exec_command"),
        ToolResultEvent(tool_use_id="t1", tool_name="exec_command", result="ok"),
    ]
    runtime = _runtime(mgr, turns)
    broadcaster = install_tasks_broadcaster(runtime)
    try:
        handle = await runtime.enqueue(_envelope(MAIN), "work", run_kind=run_kinds.SESSION_TURN)
        await _wait(turns._ev(turns.started, "work"))
        await broadcaster.drain()
        await turns.advance("work")
        await broadcaster.drain()
        await turns.advance("work")
        await broadcaster.drain()
        await _finish(runtime, turns, "work", handle.task_id)
        await broadcaster.drain()
    finally:
        broadcaster.uninstall()

    assert agent.frames == [] and channel.frames == []
    assert {name for name, _ in console.frames} == {TASKS_CHANGED}
    seen = [reason for _, payload in console.frames for reason in payload["reasons"]]
    assert {"queued", "running", "tool", "finished"} <= set(seen)
    for _, payload in console.frames:
        assert set(payload) == {"reasons"}
        text = json.dumps(payload)
        for leaked in (MAIN, "main", "exec_command", handle.task_id):
            assert leaked not in text, leaked


async def test_a_burst_of_changes_is_one_frame(mgr: SessionManager) -> None:
    sent: list[dict[str, Any]] = []

    async def _broadcast(_event: str, payload: dict[str, Any]) -> None:
        sent.append(payload)

    from agentos.gateway.tasks_broadcast import TasksBroadcaster

    broadcaster = TasksBroadcaster(asyncio.get_running_loop(), _broadcast)
    for reason in ("queued", "running", "queued", "tool", "not-a-reason"):
        broadcaster(reason)
    await broadcaster.drain()
    assert sent == [{"reasons": ["queued", "running", "tool"]}]


# ── What stays as it was ──────────────────────────────────────────────────


async def test_per_session_task_events_are_unchanged(mgr: SessionManager) -> None:
    await mgr.create(MAIN, agent_id="main")
    emitted: list[tuple[str, str, dict[str, Any]]] = []

    async def emitter(session_key: str, event: str, payload: dict[str, Any]) -> None:
        emitted.append((session_key, event, payload))

    turns = _Turns()
    turns.events["work"] = [ToolUseStartEvent(tool_use_id="t1", tool_name="read_file")]
    runtime = _runtime(mgr, turns, event_emitter=emitter)
    changes: list[str] = []
    runtime.add_change_listener(changes.append)
    handle = await runtime.enqueue(_envelope(MAIN), "work", run_kind=run_kinds.SESSION_TURN)
    await _wait(turns._ev(turns.started, "work"))
    await turns.advance("work")
    await _finish(runtime, turns, "work", handle.task_id)

    task_events = [
        (key, name, payload) for key, name, payload in emitted if name.startswith("task.")
    ]
    assert [(key, name) for key, name, _ in task_events] == [
        (MAIN, "task.queued"),
        (MAIN, "task.running"),
        (MAIN, "task.succeeded"),
    ]
    assert set(task_events[0][2]) == {"task_id", "session_key", "queue_depth", "queue_position"}
    assert set(task_events[1][2]) == {"task_id", "session_key"}
    assert changes == ["queued", "running", "tool", "finished"]
    record = await runtime.status(handle.task_id)
    assert record.status == "succeeded"
    assert runtime.live_tasks() == []


async def test_an_observer_that_raises_never_reaches_the_stream() -> None:
    seen: list[str] = []
    emitted: list[str] = []

    async def stream() -> AsyncIterator[Any]:
        yield ToolUseStartEvent(tool_use_id="t1", tool_name="read_file")
        yield DoneEvent(text="ok")

    def observer(_event: Any) -> None:
        raise RuntimeError("bookkeeping broke")

    async def sink(event: Any) -> None:
        seen.append(event.kind)

    async def emit(_key: str, event: str, _payload: Any) -> None:
        emitted.append(event)

    await _emit_task_runtime_stream_events(
        stream(), MAIN, emit, idle_timeout=None, stream_event_sink=sink, stream_observer=observer
    )
    assert seen == ["tool_use_start", "done"]
    assert "session.event.done" in emitted
    # Without an observer (every existing caller) the stream runs as before.
    seen.clear()
    await _emit_task_runtime_stream_events(
        stream(), MAIN, emit, idle_timeout=None, stream_event_sink=sink
    )
    assert seen == ["tool_use_start", "done"]


# ── Finished rows: by finish time, in a read bounded by the limit ─────────


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """A clock that moves 10 ms per reading (runtime times and the ledger's ``updated_at``)."""
    from agentos.gateway import task_runtime
    from agentos.session import storage

    now = [1_800_000_000_000]

    def _tick() -> int:
        now[0] += 10
        return now[0]

    monkeypatch.setattr(task_runtime, "_epoch_time_ms", _tick)
    monkeypatch.setattr(storage, "_now_ms", _tick)
    return now


async def test_a_long_run_that_ends_after_a_later_short_one_is_listed_first(
    mgr: SessionManager, clock: list[int]
) -> None:
    await mgr.create(MAIN, agent_id="main")
    await mgr.create(OTHER, agent_id="coder")
    turns = _Turns()
    runtime = _runtime(mgr, turns)
    long = await runtime.enqueue(_envelope(MAIN), "long", run_kind=run_kinds.SESSION_TURN)
    await _wait(turns._ev(turns.started, "long"))
    short = await runtime.enqueue(
        _envelope(OTHER, "coder"), "short", run_kind=run_kinds.SESSION_TURN
    )
    await _finish(runtime, turns, "short", short.task_id)
    await _finish(runtime, turns, "long", long.task_id)
    # The ledger stamps ``created_at`` with the wall clock: make the order of
    # queueing explicit (the long run was queued a second earlier).
    for task_id, created in ((long.task_id, 1_000), (short.task_id, 2_000)):
        await mgr.storage.conn.execute(
            "UPDATE agent_tasks SET created_at = ? WHERE task_id = ?", (created, task_id)
        )
    await mgr.storage.conn.commit()

    rows = await _rows(_operator(mgr, runtime), {"includeRecent": True})
    assert [r["taskId"] for r in rows] == [long.task_id, short.task_id]
    assert rows[0]["finishedAt"] > rows[1]["finishedAt"]


async def test_system_runs_filling_the_window_do_not_hide_a_finished_run(
    mgr: SessionManager, clock: list[int]
) -> None:
    await mgr.create(MAIN, agent_id="main")
    await mgr.create(OTHER, agent_id="main")
    turns = _Turns()
    runtime = _runtime(mgr, turns)
    chat = await runtime.enqueue(_envelope(MAIN), "chat", run_kind=run_kinds.SESSION_TURN)
    await _finish(runtime, turns, "chat", chat.task_id)
    for n in range(8):
        kind = run_kinds.HEARTBEAT if n % 2 else run_kinds.MEMORY_NUDGE
        handle = await runtime.enqueue(_envelope(OTHER), f"sys{n}", run_kind=kind)
        await _finish(runtime, turns, f"sys{n}", handle.task_id)

    rows = await _rows(_operator(mgr, runtime), {"includeRecent": True, "recentLimit": 2})
    assert [r["taskId"] for r in rows] == [chat.task_id]
    system = await _rows(
        _operator(mgr, runtime),
        {"includeRecent": True, "recentLimit": 2, "kinds": ["heartbeat", "memory"]},
    )
    assert len(system) == 2 and {r["kind"] for r in system} <= {"heartbeat", "memory"}


@pytest.mark.parametrize(
    "kinds",
    [None, ["cron"], ["main", "heartbeat", "memory"], ["subagent", "channel", "acp"]],
)
async def test_the_finished_read_walks_an_index(mgr: SessionManager, kinds: Any) -> None:
    """EXPLAIN the statements ``tasks.active`` really runs for its finished rows."""
    await mgr.create(MAIN, agent_id="main")
    turns = _Turns()
    runtime = _runtime(mgr, turns)
    for n in range(3):
        handle = await runtime.enqueue(_envelope(MAIN), f"m{n}", run_kind=run_kinds.SESSION_TURN)
        await _finish(runtime, turns, f"m{n}", handle.task_id)
    ran: list[str] = []
    await mgr.storage.conn.set_trace_callback(ran.append)
    try:
        params: dict[str, Any] = {"includeLive": False, "includeRecent": True}
        if kinds is not None:
            params["kinds"] = kinds
        await _rows(_operator(mgr, runtime), params)
    finally:
        await mgr.storage.conn.set_trace_callback(None)

    reads = [sql for sql in ran if "FROM agent_tasks" in sql]
    # One read per end status (``blocked`` among them), each bounded by the limit.
    assert len(reads) == 6, reads
    assert any("status = 'blocked'" in sql for sql in reads), reads
    for sql in reads:
        assert sql.rstrip().endswith("LIMIT 50"), sql
        async with mgr.storage.conn.execute("EXPLAIN QUERY PLAN " + sql) as cur:
            plan = " ".join(str(row[-1]) for row in await cur.fetchall())
        assert "USING INDEX idx_agent_tasks_status_updated" in plan, plan
        assert "SCAN" not in plan and "TEMP B-TREE" not in plan, plan


async def test_kinds_without_main_read_only_their_run_kinds(
    mgr: SessionManager, clock: list[int]
) -> None:
    await mgr.create(MAIN, agent_id="main")
    await mgr.create(OTHER, agent_id="main")
    turns = _Turns()
    runtime = _runtime(mgr, turns)
    cron = await runtime.enqueue(_envelope(OTHER), "cron", run_kind=run_kinds.CRON_TURN)
    await _finish(runtime, turns, "cron", cron.task_id)
    # Newer chat turns fill a window of two.
    for n in range(4):
        handle = await runtime.enqueue(_envelope(MAIN), f"chat{n}", run_kind=run_kinds.SESSION_TURN)
        await _finish(runtime, turns, f"chat{n}", handle.task_id)

    rows = await _rows(
        _operator(mgr, runtime),
        {"includeLive": False, "includeRecent": True, "recentLimit": 2, "kinds": ["cron"]},
    )
    assert [r["taskId"] for r in rows] == [cron.task_id]


async def test_only_finished_rows_when_live_ones_are_not_asked_for(mgr: SessionManager) -> None:
    await mgr.create(MAIN, agent_id="main")
    await mgr.create(OTHER, agent_id="main")
    turns = _Turns()
    runtime = _runtime(mgr, turns)
    done = await runtime.enqueue(_envelope(OTHER), "done", run_kind=run_kinds.SESSION_TURN)
    await _finish(runtime, turns, "done", done.task_id)
    running = await runtime.enqueue(_envelope(MAIN), "run", run_kind=run_kinds.SESSION_TURN)
    await _wait(turns._ev(turns.started, "run"))

    rows = await _rows(_operator(mgr, runtime), {"includeLive": False, "includeRecent": True})
    assert [r["taskId"] for r in rows] == [done.task_id]
    await _finish(runtime, turns, "run", running.task_id)


async def test_a_live_turn_names_the_parent_its_session_row_records(mgr: SessionManager) -> None:
    await mgr.create(CHILD, agent_id="main", spawned_by=MAIN, parent_session_key=MAIN)
    turns = _Turns()
    runtime = _runtime(mgr, turns)
    # A message typed into a subagent's session: not a child run, its row says whose it is.
    handle = await runtime.enqueue(_envelope(CHILD), "hi", run_kind=run_kinds.SESSION_TURN)
    await _wait(turns._ev(turns.started, "hi"))
    (row,) = await _rows(_operator(mgr, runtime))
    assert row["parentSessionKey"] == MAIN
    await _finish(runtime, turns, "hi", handle.task_id)


# ── The runtime's own bookkeeping ─────────────────────────────────────────


async def test_a_raising_change_listener_never_stops_a_task_from_ending(
    mgr: SessionManager,
) -> None:
    await mgr.create(MAIN, agent_id="main")
    turns = _Turns()
    runtime = _runtime(mgr, turns)

    def _broken(_reason: str) -> None:
        raise RuntimeError("listener broke")

    runtime.add_change_listener(_broken)
    handle = await runtime.enqueue(_envelope(MAIN), "work", run_kind=run_kinds.SESSION_TURN)
    await _wait(turns._ev(turns.started, "work"))
    turns._ev(turns.release, "work").set()
    record = await runtime.wait(handle.task_id, timeout=2)
    assert record.status == "succeeded"
    assert runtime.live_tasks() == []


async def test_model_output_clears_a_tool_the_engine_dropped(mgr: SessionManager) -> None:
    await mgr.create(MAIN, agent_id="main")
    turns = _Turns()
    turns.events["work"] = [
        ToolUseStartEvent(tool_use_id="t1", tool_name="read_file"),
        # The engine dropped the call (no result): the model speaks again.
        TextDeltaEvent(text="Let me try that differently."),
        # A start without an id is not followed.
        ToolUseStartEvent(tool_use_id="", tool_name="exec_command"),
    ]
    runtime = _runtime(mgr, turns)
    handle = await runtime.enqueue(_envelope(MAIN), "work", run_kind=run_kinds.SESSION_TURN)
    await _wait(turns._ev(turns.started, "work"))
    ctx = _operator(mgr, runtime)

    await turns.advance("work")
    assert (await _rows(ctx))[0]["currentTool"] == "read_file"
    await turns.advance("work")
    assert (await _rows(ctx))[0]["currentTool"] is None
    await turns.advance("work")
    (row,) = await _rows(ctx)
    assert row["currentTool"] is None and row["toolStartedAt"] is None
    await _finish(runtime, turns, "work", handle.task_id)


async def test_an_async_or_broken_harness_list_never_fails_the_read(
    mgr: SessionManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    await mgr.create(HARNESS, agent_id="main", origin={"kind": "acp", "agent_id": "claude"})
    turns = _Turns()
    runtime = _runtime(mgr, turns)
    handle = await runtime.enqueue(_envelope(HARNESS), "go", run_kind=run_kinds.ACP)
    await _wait(turns._ev(turns.started, "go"))

    async def _async_list() -> list[dict[str, Any]]:
        return [{"session_key": HARNESS, "activity_kind": "edit", "turn_tool_calls": 1}]

    monkeypatch.setattr(rpc_acp, "_manager", SimpleNamespace(list_sessions=_async_list))
    (row,) = await _rows(_operator(mgr, runtime))
    assert row["acpActivity"]["kind"] == "edit"

    monkeypatch.setattr(rpc_acp, "_manager", SimpleNamespace(list_sessions=lambda: 42))
    (row,) = await _rows(_operator(mgr, runtime))
    assert row["kind"] == "acp" and row.get("acpActivity") is None
    await _finish(runtime, turns, "go", handle.task_id)


async def test_a_row_whose_session_cannot_be_read_shows_no_tool(
    mgr: SessionManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without its session row a turn might be a coding agent's: fail closed."""
    await mgr.create(HARNESS, agent_id="main", origin={"kind": "acp", "agent_id": "claude"})
    turns = _Turns()
    # A message typed into the harness session; the harness labels a step ``.env``.
    turns.events["hi"] = [ToolUseStartEvent(tool_use_id="t1", tool_name=".env")]
    runtime = _runtime(mgr, turns)
    handle = await runtime.enqueue(_envelope(HARNESS), "hi", run_kind=run_kinds.SESSION_TURN)
    await _wait(turns._ev(turns.started, "hi"))
    await turns.advance("hi")

    async def _broken(*_args: Any) -> Any:
        raise RuntimeError("database is locked")

    monkeypatch.setattr(mgr.storage, "get_sessions_by_keys", _broken)
    monkeypatch.setattr(mgr.storage, "get_session", _broken)
    (row,) = await _rows(_operator(mgr, runtime))
    assert row["currentTool"] is None
    assert ".env" not in json.dumps(row)
    await _finish(runtime, turns, "hi", handle.task_id)


async def test_a_failed_batch_read_falls_back_to_one_read_per_session(
    mgr: SessionManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    await mgr.create(HARNESS, agent_id="main", origin={"kind": "acp"}, display_name="Fix the build")
    turns = _Turns()
    runtime = _runtime(mgr, turns)
    handle = await runtime.enqueue(_envelope(HARNESS), "hi", run_kind=run_kinds.SESSION_TURN)
    await _wait(turns._ev(turns.started, "hi"))

    async def _broken(*_args: Any) -> Any:
        raise RuntimeError("one row does not deserialise")

    monkeypatch.setattr(mgr.storage, "get_sessions_by_keys", _broken)
    (row,) = await _rows(_operator(mgr, runtime))
    assert row["kind"] == "acp" and row["cancel"] == "acp"
    assert row["title"] == "Fix the build"
    await _finish(runtime, turns, "hi", handle.task_id)
