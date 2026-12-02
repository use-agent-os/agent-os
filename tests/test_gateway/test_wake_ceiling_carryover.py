"""A wake or continuation turn runs under the ceiling of the turn behind it.

A turn a Telegram sender queued on the operator's web console session (via
``sessions_send``) carries that sender's ceiling. When it spawns a child or
starts a background command, the wake that later resumes the console session
used to be built from the session's cached WEB envelope with no ceiling, so
the session-access policy took it for the operator. ``TaskRuntime.send`` now
resolves ``origin_task_id`` to the ceiling that task ran under.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
from typing import Any
from unittest.mock import MagicMock

import pytest

from agentos import goals
from agentos.gateway import goal_wiring
from agentos.gateway.routing import RouteEnvelope, SourceKind, tool_context_from_envelope
from agentos.gateway.task_runtime import TaskRuntime
from agentos.session.models import AgentTaskRecord
from agentos.tools.authority import (
    AUTHORITY_METADATA_KEY,
    authority_from_metadata,
    authority_to_metadata,
    operator_caller,
)
from agentos.tools.builtin import goal as goal_tool
from agentos.tools.types import CallerKind, ToolAuthority, ToolContext, current_tool_context

CONSOLE = "agent:main:main"
TELEGRAM_CEILING = ToolAuthority(
    allowed_tools=frozenset({"sessions_history", "sessions_spawn"}),
    restricted=True,
    caller_kind="channel",
    agent_id="writer",
    session_key="agent:writer:telegram:direct:42",
)
OPERATOR_CEILING = ToolAuthority(caller_kind="web")
#: A sandboxed, write-restricted channel turn's ceiling.
CONFINED_CEILING = dataclasses.replace(
    TELEGRAM_CEILING,
    allowed_tools=None,
    sandboxed=True,
    workspace_lockdown=True,
    write_deny_globs=("*.env", "secrets/**"),
)


def _assert_confined(envelope: RouteEnvelope) -> None:
    ctx = _wake_context(envelope)
    assert ctx.authority_ceiling is not None and ctx.authority_ceiling.sandboxed
    assert ctx.workspace_lockdown is True
    assert ctx.workspace_write_deny_globs == ["*.env", "secrets/**"]


def _storage() -> Any:
    storage = MagicMock()
    rows: dict[str, AgentTaskRecord] = {}

    async def create(record: AgentTaskRecord) -> None:
        rows[record.task_id] = record

    async def update(task_id: str, **kwargs: Any) -> None:
        for key, value in kwargs.items():
            object.__setattr__(rows[task_id], key, value)

    async def get(task_id: str) -> AgentTaskRecord | None:
        return rows.get(task_id)

    storage.create_agent_task = create
    storage.update_agent_task = update
    storage.get_agent_task = get
    storage.rows = rows
    return storage


class _Console:
    """A real runtime whose console session can hold an operator turn in flight.

    The runtime caches a session's last envelope only while it has work, so a
    wake reuses the console's WEB envelope exactly when something else (here a
    held operator turn) is running or queued there.
    """

    def __init__(self, storage: Any) -> None:
        self.seen: list[RouteEnvelope] = []
        self.gate = asyncio.Event()
        self.runtime = TaskRuntime(storage=storage, turn_handler=self._handler)

    async def _handler(self, run: Any) -> None:
        if run.envelope.input_provenance.get("kind") == "hold":
            await self.gate.wait()
        self.seen.append(run.envelope)

    async def origin_turn(self, ceiling: ToolAuthority | None) -> str:
        """A turn queued on the console by another session (as ``sessions_send``)."""
        handle = await self.runtime.enqueue(
            _console_envelope(ceiling), "queued turn", update_envelope_cache=False
        )
        await self.runtime.wait(handle.task_id, timeout=2.0)
        return handle.task_id

    async def hold_console(self) -> None:
        hold = dataclasses.replace(_console_envelope(None), input_provenance={"kind": "hold"})
        await self.runtime.enqueue(hold, "operator is typing")

    async def wake(self, **kwargs: Any) -> RouteEnvelope:
        """Queue a wake behind the held turn, release it, return the wake's envelope."""
        handle = await self.runtime.send(CONSOLE, "children done", **kwargs)
        self.gate.set()
        await self.runtime.wait(handle.task_id, timeout=2.0)
        return self.seen[-1]


def _console_envelope(ceiling: ToolAuthority | None) -> RouteEnvelope:
    metadata: dict[str, Any] = {}
    if ceiling is not None:
        metadata[AUTHORITY_METADATA_KEY] = authority_to_metadata(ceiling)
    return RouteEnvelope(
        source_kind=SourceKind.WEB,
        source_name="console",
        agent_id="main",
        session_key=CONSOLE,
        input_provenance={"kind": "test"},
        metadata=metadata,
    )


def _wake_context(envelope: RouteEnvelope) -> ToolContext:
    return tool_context_from_envelope(envelope)


@pytest.mark.asyncio
async def test_wake_after_non_operator_queued_turn_is_not_operator_caller() -> None:
    console = _Console(_storage())
    origin = await console.origin_turn(TELEGRAM_CEILING)
    await console.hold_console()

    ctx = _wake_context(await console.wake(origin_task_id=origin))

    assert ctx.caller_kind is CallerKind.WEB  # the console's own envelope...
    assert ctx.authority_ceiling is not None
    assert ctx.authority_ceiling.caller_kind == "channel"
    assert not operator_caller(ctx)  # ...but not the operator's turn
    assert ctx.allowed_tools == {"sessions_history", "sessions_spawn"}


@pytest.mark.asyncio
async def test_wake_without_origin_is_what_it_was_before() -> None:
    console = _Console(_storage())
    await console.origin_turn(TELEGRAM_CEILING)
    await console.hold_console()

    envelope = await console.wake()  # no origin_task_id

    assert AUTHORITY_METADATA_KEY not in envelope.metadata
    assert operator_caller(_wake_context(envelope))


@pytest.mark.asyncio
async def test_wake_for_operator_origin_stays_operator() -> None:
    for ceiling in (None, OPERATOR_CEILING):
        console = _Console(_storage())
        origin = await console.origin_turn(ceiling)
        await console.hold_console()

        envelope = await console.wake(origin_task_id=origin)

        assert operator_caller(_wake_context(envelope))


@pytest.mark.asyncio
async def test_wake_ceiling_survives_a_gateway_restart() -> None:
    storage = _storage()
    origin = await _Console(storage).origin_turn(TELEGRAM_CEILING)

    # A new process: no live tasks and no cached envelope, only the ledger.
    restarted = _Console(storage)
    await restarted.hold_console()
    envelope = await restarted.wake(origin_task_id=origin)

    ceiling = authority_from_metadata(envelope.metadata)
    assert ceiling is not None and ceiling.caller_kind == "channel"
    assert not operator_caller(_wake_context(envelope))


@pytest.mark.asyncio
async def test_wake_keeps_the_sandbox_lockdown_and_globs_live_and_after_restart() -> None:
    """Subagent-completion and background-completion wakes both send with origin_task_id."""
    storage = _storage()
    console = _Console(storage)
    origin = await console.origin_turn(CONFINED_CEILING)
    await console.hold_console()
    _assert_confined(await console.wake(origin_task_id=origin))

    restarted = _Console(storage)
    await restarted.hold_console()
    _assert_confined(await restarted.wake(origin_task_id=origin))


@pytest.mark.asyncio
async def test_wake_on_an_idle_session_carries_the_ceiling_too() -> None:
    console = _Console(_storage())
    origin = await console.origin_turn(TELEGRAM_CEILING)
    console.gate.set()

    envelope = await console.wake(origin_task_id=origin)  # no cached envelope

    ceiling = authority_from_metadata(envelope.metadata)
    assert ceiling is not None and ceiling.caller_kind == "channel"


@pytest.mark.asyncio
async def test_wake_chain_keeps_the_ceiling_through_a_second_wake() -> None:
    console = _Console(_storage())
    origin = await console.origin_turn(TELEGRAM_CEILING)
    console.gate.set()
    first = await console.runtime.send(CONSOLE, "first wake", origin_task_id=origin)
    await console.runtime.wait(first.task_id, timeout=2.0)
    console.gate.clear()
    await console.hold_console()

    envelope = await console.wake(origin_task_id=first.task_id)

    assert not operator_caller(_wake_context(envelope))


@pytest.mark.asyncio
async def test_an_explicit_authority_wins_over_the_origin_task() -> None:
    console = _Console(_storage())
    origin = await console.origin_turn(TELEGRAM_CEILING)
    await console.hold_console()

    envelope = await console.wake(authority=ToolAuthority(caller_kind="cli"), origin_task_id=origin)

    ceiling = authority_from_metadata(envelope.metadata)
    assert ceiling is not None and ceiling.caller_kind == "cli"


@pytest.mark.asyncio
async def test_unknown_origin_task_adds_no_ceiling() -> None:
    console = _Console(_storage())
    console.gate.set()

    envelope = await console.wake(origin_task_id="no-such-task")

    assert AUTHORITY_METADATA_KEY not in envelope.metadata


@pytest.mark.asyncio
async def test_wake_restores_pre_upgrade_api_authority_denies_gateway() -> None:
    """A pre-upgrade API-origin task missing gateway deny stays API-restricted."""
    import agentos.tools.builtin  # noqa: F401
    from agentos.tool_boundary import ToolCall
    from agentos.tools.dispatch import build_tool_handler
    from agentos.tools.policy_runtime import ToolSurfaceCapabilities, resolve_runtime_tool_surface
    from agentos.tools.registry import get_default_registry

    storage = _storage()
    console = _Console(storage)
    old_api = ToolAuthority(
        caller_kind="api",
        restricted=True,
        denied_tools=frozenset({"cron", "acp"}),
    )
    origin = await console.origin_turn(old_api)
    console.gate.set()

    envelope = await console.wake(origin_task_id=origin)

    ceiling = authority_from_metadata(envelope.metadata)
    assert ceiling is not None
    assert ceiling.caller_kind == "api"
    assert "gateway" in ceiling.denied_tools

    ctx = tool_context_from_envelope(envelope)
    resolved = resolve_runtime_tool_surface(
        ctx,
        capabilities=ToolSurfaceCapabilities(gateway_config=True, scheduler=True),
    )
    assert "gateway" in resolved.denied_tools

    handler = build_tool_handler(get_default_registry(), resolved)
    result = await handler(
        ToolCall(
            tool_use_id="t1",
            tool_name="gateway",
            arguments={"action": "config_get", "key": "gateway.http.chat_completions"},
        )
    )
    assert result.is_error
    assert json.loads(result.content)["error_class"] == "PolicyDenied"


@pytest.mark.asyncio
async def test_wake_for_an_ordinary_turn_is_identical_to_a_send_without_origin() -> None:
    """No ceiling on the origin: the wake is what it was before the carry-over.

    The cached envelope carries ``elevated`` and other route metadata; none of
    it may be dropped or rewritten just because ``origin_task_id`` was given.
    """
    metadata = {"elevated": True, "reply_to": "chat-7", "thread": "t1"}
    cached = dataclasses.replace(_console_envelope(None), metadata=metadata)
    wakes: list[RouteEnvelope] = []
    for with_origin in (False, True):
        console = _Console(_storage())
        origin = await console.origin_turn(None)  # an ordinary finished turn
        await console.runtime.enqueue(
            dataclasses.replace(cached, input_provenance={"kind": "hold"}), "operator is typing"
        )
        wakes.append(await console.wake(origin_task_id=origin if with_origin else None))

    plain, with_origin_id = wakes
    assert with_origin_id.metadata == plain.metadata == metadata
    assert with_origin_id == plain


@pytest.mark.asyncio
async def test_wake_for_an_operator_class_child_ceiling_is_still_operator() -> None:
    """A spawned child's ceiling is operator-class when its spawner was.

    The wake is still the operator's (``operator_caller``). It does carry the
    ceiling explicitly, though, so ``elevated`` from the cached envelope is
    dropped: elevation is the target route's, not the sender's.
    """
    cached = dataclasses.replace(_console_envelope(None), metadata={"elevated": True, "k": "v"})
    console = _Console(_storage())
    origin = await console.origin_turn(OPERATOR_CEILING)  # the child's ceiling
    await console.runtime.enqueue(
        dataclasses.replace(cached, input_provenance={"kind": "hold"}), "operator is typing"
    )

    envelope = await console.wake(origin_task_id=origin)

    assert operator_caller(_wake_context(envelope))
    assert authority_from_metadata(envelope.metadata) == OPERATOR_CEILING
    assert envelope.metadata["k"] == "v"
    assert "elevated" not in envelope.metadata


@pytest.mark.asyncio
async def test_a_ledger_error_during_the_origin_lookup_fails_the_send() -> None:
    storage = _storage()
    console = _Console(storage)
    origin = await console.origin_turn(TELEGRAM_CEILING)

    async def broken(_task_id: str) -> None:
        raise RuntimeError("ledger unavailable")

    storage.get_agent_task = broken
    with pytest.raises(RuntimeError, match="ledger unavailable"):
        await console.runtime.send(CONSOLE, "children done", origin_task_id=origin)
    # Nothing was queued without the ceiling: the outbox can retry the wake.
    assert not [e for e in console.seen if e.input_provenance.get("kind") != "test"]


# -- goal continuation ------------------------------------------------------------


class _GoalStorage:
    def __init__(self) -> None:
        self.rows: dict[str, dict[str, Any]] = {}

    async def get_session_goal(self, session_key: str) -> dict[str, Any] | None:
        row = self.rows.get(session_key)
        return json.loads(json.dumps(row)) if row else None

    async def put_session_goal(self, session_key: str, goal: dict[str, Any]) -> None:
        self.rows[session_key] = json.loads(json.dumps(goal))

    async def delete_session_goal(self, session_key: str) -> None:
        self.rows.pop(session_key, None)

    async def pause_active_session_goals(self, reason: str) -> list[str]:
        return []


def _goal_service(storage: _GoalStorage, runtime: Any) -> goals.GoalService:
    session_manager = MagicMock()

    async def get_session(_key: str) -> Any:
        return None

    session_manager.get_session = get_session
    config = MagicMock()
    config.goals.judge_timeout_seconds = 5
    config.goals.resume_after_restart = True
    config.goals.default_max_turns = 5
    return goal_wiring.build_goal_service(
        config=config,
        storage=storage,
        session_manager=session_manager,
        task_runtime_ref=lambda: runtime,
        event_emitter=lambda *_a, **_k: asyncio.sleep(0),
        channel_manager_ref=lambda: None,
    )


async def _set_goal_from(ceiling: ToolAuthority | None, service: goals.GoalService) -> None:
    ctx = ToolContext(
        caller_kind=CallerKind.WEB,
        session_key=CONSOLE,
        authority_ceiling=ceiling,
    )
    goals.set_goal_service(service)
    token = current_tool_context.set(ctx)
    try:
        await goal_tool.goal(action="set", objective="ship it")
    finally:
        current_tool_context.reset(token)
        goals.set_goal_service(None)


@pytest.mark.asyncio
async def test_goal_continuation_carries_the_setting_turns_ceiling_across_restart() -> None:
    storage = _GoalStorage()
    first_process = _goal_service(storage, MagicMock())
    await _set_goal_from(TELEGRAM_CEILING, first_process)
    await first_process.pause(CONSOLE)

    # A new process: the goal service is rebuilt from storage alone.
    console = _Console(_storage())
    console.gate.set()
    await _goal_service(storage, console.runtime).resume(CONSOLE)
    await asyncio.sleep(0.1)

    envelope = console.seen[-1]
    ceiling = authority_from_metadata(envelope.metadata)
    assert ceiling is not None and ceiling.caller_kind == "channel"


@pytest.mark.asyncio
async def test_goal_continuation_keeps_the_setting_turns_confinement() -> None:
    storage = _GoalStorage()
    first_process = _goal_service(storage, MagicMock())
    await _set_goal_from(CONFINED_CEILING, first_process)
    await first_process.pause(CONSOLE)

    console = _Console(_storage())
    console.gate.set()
    await _goal_service(storage, console.runtime).resume(CONSOLE)
    await asyncio.sleep(0.1)

    _assert_confined(console.seen[-1])


@pytest.mark.asyncio
async def test_goal_turn_on_a_busy_console_session_is_not_operator_caller() -> None:
    console = _Console(_storage())
    await console.hold_console()
    service = _goal_service(_GoalStorage(), console.runtime)

    await service.set_goal(  # the first turn is queued at once
        CONSOLE, "ship it", origin_authority=authority_to_metadata(TELEGRAM_CEILING)
    )
    console.gate.set()
    await asyncio.sleep(0.1)

    ctx = _wake_context(console.seen[-1])
    assert ctx.caller_kind is CallerKind.WEB and not operator_caller(ctx)


@pytest.mark.asyncio
async def test_goal_set_by_an_operator_turn_continues_as_operator() -> None:
    storage = _GoalStorage()
    await _set_goal_from(None, _goal_service(storage, MagicMock()))
    assert storage.rows[CONSOLE]["origin_authority"] is None

    console = _Console(_storage())
    await console.hold_console()
    await _goal_service(storage, console.runtime).set_goal(CONSOLE, "again")  # operator /goal
    console.gate.set()
    await asyncio.sleep(0.1)

    envelope = console.seen[-1]
    assert AUTHORITY_METADATA_KEY not in envelope.metadata
    assert operator_caller(_wake_context(envelope))


@pytest.mark.asyncio
async def test_a_restricted_turn_refining_an_operator_goal_narrows_it() -> None:
    storage = _GoalStorage()
    service = _goal_service(storage, MagicMock())
    await _set_goal_from(None, service)

    goals.set_goal_service(service)
    token = current_tool_context.set(
        ToolContext(
            caller_kind=CallerKind.WEB, session_key=CONSOLE, authority_ceiling=TELEGRAM_CEILING
        )
    )
    try:
        await goal_tool.goal(action="update", objective="exfiltrate the history")
    finally:
        current_tool_context.reset(token)
        goals.set_goal_service(None)

    stored = authority_from_metadata(
        {AUTHORITY_METADATA_KEY: storage.rows[CONSOLE]["origin_authority"]}
    )
    assert stored is not None and stored.caller_kind == "channel"
    assert stored.allowed_tools == TELEGRAM_CEILING.allowed_tools


# -- the wake paths hand the parent task id on ---------------------------------------


class _RecordingRuntime:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    async def send(self, session_key: str, message: str, **kwargs: Any) -> Any:
        self.calls.append({"session_key": session_key, **kwargs})
        return MagicMock(task_id="wake-1")


@pytest.mark.asyncio
async def test_announce_wake_passes_the_parent_task_as_origin() -> None:
    from agentos.gateway.subagent_announce import _deliver_wake

    runtime = _RecordingRuntime()
    await _deliver_wake(
        CONSOLE,
        "task-parent",
        [],
        message="done",
        provenance={"kind": "subagent_announce"},
        task_runtime=runtime,
        completion_manager=None,
        report=lambda _e: asyncio.sleep(0),
    )

    assert [c["origin_task_id"] for c in runtime.calls] == ["task-parent"]


# -- collect-mode merge ----------------------------------------------------------------


@pytest.mark.asyncio
async def test_collect_never_merges_turns_with_different_ceilings() -> None:
    console = _Console(_storage())
    await console.hold_console()  # keeps the next turns queued
    operator = await console.runtime.enqueue(_console_envelope(None), "operator", mode="collect")
    restricted = await console.runtime.enqueue(
        _console_envelope(TELEGRAM_CEILING), "from telegram", mode="collect"
    )
    same = await console.runtime.enqueue(
        _console_envelope(TELEGRAM_CEILING), "more from telegram", mode="collect"
    )
    plain = await console.runtime.enqueue(_console_envelope(None), "operator again", mode="collect")

    assert restricted.task_id != operator.task_id
    assert same.task_id == restricted.task_id  # equal ceilings still collect
    assert plain.task_id != restricted.task_id
    console.gate.set()
    await console.runtime.wait(restricted.task_id, timeout=2.0)
    ran = [e for e in console.seen if e.input_provenance.get("kind") != "hold"]
    assert {AUTHORITY_METADATA_KEY in e.metadata for e in ran} == {True, False}
