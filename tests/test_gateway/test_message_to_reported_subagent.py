"""A message sent to a subagent after it reported to its parent.

The subagent stays open, so the message runs a turn on it. That turn is not
the delegated run:

* the session row keeps its record of that run (status, times) and the parent
  is not told a second time;
* it takes no child slot, but it is work: stopping or killing the parent
  stops it;
* it cannot be woken, so it may not spawn;
* ``subagents steer`` reaches the subagent, ``subagents kill`` stops such a
  turn and closes the session for good.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from test_nested_coordinator_wake import (  # noqa: F401 - fixtures
    ASIDE,
    MAIN,
    _Chat,
    _Rig,
    _settled,
    _Team,
    _until,
    rigs,
    storage,
)

from agentos.gateway import subagent_announce
from agentos.gateway.routing import RouteEnvelope, SourceKind, tool_context_from_envelope
from agentos.session.manager import SessionManager
from agentos.session.models import AgentTaskStatus
from agentos.session.storage import SessionStorage
from agentos.session_messaging.errors import SessionNotOpenError
from agentos.tools.builtin import sessions as sessions_tool
from agentos.tools.types import ToolError, current_tool_context

_RUN_RECORD = ("status", "started_at", "ended_at", "runtime_ms", "lifecycle")


async def _reported_writer(
    rigs: Callable[[_Team, _Chat], _Rig],  # noqa: F811 - the fixture
    storage: SessionStorage,  # noqa: F811 - the fixture
) -> tuple[_Rig, _Team, _Chat, str, dict[str, Any]]:
    """Main handed work to a writer, which answered; main was woken with it."""
    team = _Team(
        SessionManager(storage, inject_time_prefix=False), {"main": ["writer"]}, hold_asides=True
    )
    chat = _Chat()
    rig = rigs(team, chat)
    await rig.ask("write the note")
    await _until(lambda: bool(team.keys("writer")), "the writer")
    running = team.key("writer")
    # Its own run: not over, and free to spawn.
    assert not await subagent_announce.subagent_run_over(running, session_manager=rig.manager)
    await sessions_tool.refuse_spawn_after_report(rig.manager, running)
    team.gate.set()
    await _until(lambda: bool(chat.sent), "your chat")
    await _settled(rig)
    writer = team.key("writer")
    (reported,) = await rig.completions_on(MAIN)
    assert (reported["child_session_key"], reported["status"]) == (writer, "succeeded")
    rig.manager.attach_task_runtime(rig.runtime)  # as the gateway does at boot
    return rig, team, chat, writer, reported


async def _run_record(rig: _Rig, session_key: str) -> dict[str, Any]:
    node = await rig.manager.get_session(session_key)
    assert node is not None
    return {name: getattr(node, name) for name in _RUN_RECORD}


async def _status_of(rig: _Rig, task_id: str) -> Any:
    return (await rig.runtime.status(task_id)).status


async def test_the_row_keeps_the_run_and_the_parent_is_not_told_twice(
    rigs: Callable[[_Team, _Chat], _Rig],  # noqa: F811
    storage: SessionStorage,  # noqa: F811
) -> None:
    rig, team, chat, writer, reported = await _reported_writer(rigs, storage)
    before = await _run_record(rig, writer)
    assert before["status"] == "done" and before["lifecycle"] == "open"

    handle = await rig.runtime.send(writer, f"{ASIDE} one more thing")
    await _until(lambda: len(team.asides) == 1, "the follow-up turn")

    # While it runs: work the runtime knows of, on a row that still says "done".
    assert rig.runtime.has_unfinished_work(writer)
    assert writer in rig.runtime.sessions_with_unfinished_work()
    assert await _run_record(rig, writer) == before
    assert await sessions_tool._count_active_children(rig.manager, MAIN) == 0
    assert await subagent_announce.subagent_run_over(writer, session_manager=rig.manager)

    team.aside_gate.set()
    await _settled(rig)

    assert await _status_of(rig, handle.task_id) == AgentTaskStatus.SUCCEEDED
    assert not rig.runtime.has_unfinished_work(writer)
    assert await _run_record(rig, writer) == before
    assert await rig.completions_on(MAIN) == [reported]
    assert len(team.turns_of("main")) == 2
    assert len(chat.sent) == 1
    assert rig.announce_errors == []


async def test_a_turn_on_a_reported_subagent_may_not_spawn(
    rigs: Callable[[_Team, _Chat], _Rig],  # noqa: F811
    storage: SessionStorage,  # noqa: F811
) -> None:
    rig, _team, _chat, writer, _reported = await _reported_writer(rigs, storage)

    with pytest.raises(ToolError, match="already reported to its parent"):
        await sessions_tool.refuse_spawn_after_report(rig.manager, writer)
    # The session that took the report spawns as before.
    await sessions_tool.refuse_spawn_after_report(rig.manager, MAIN)
    await sessions_tool.refuse_spawn_after_report(rig.manager, None)


@pytest.mark.parametrize("spawn_runtime", ["subagent", "acp"])
async def test_the_spawn_tool_refuses_in_a_turn_on_a_reported_subagent(
    rigs: Callable[[_Team, _Chat], _Rig],  # noqa: F811
    storage: SessionStorage,  # noqa: F811
    spawn_runtime: str,
) -> None:
    """Through ``sessions_spawn`` itself, for a native child and a coding harness."""
    rig, _team, _chat, writer, _reported = await _reported_writer(rigs, storage)
    ctx = tool_context_from_envelope(
        RouteEnvelope(
            source_kind=SourceKind.SYSTEM, source_name="test", agent_id="main", session_key=writer
        )
    )
    token = current_tool_context.set(ctx)
    try:
        with pytest.raises(ToolError, match="already reported to its parent"):
            await sessions_tool.sessions_spawn(task="look into it", runtime=spawn_runtime)
    finally:
        current_tool_context.reset(token)
    children = await rig.manager.list_sessions(spawned_by=writer)
    assert children == []


async def test_stopping_the_parent_stops_the_follow_up_turn(
    rigs: Callable[[_Team, _Chat], _Rig],  # noqa: F811
    storage: SessionStorage,  # noqa: F811
) -> None:
    rig, team, chat, writer, reported = await _reported_writer(rigs, storage)
    before = await _run_record(rig, writer)
    handle = await rig.runtime.send(writer, f"{ASIDE} one more thing")
    await _until(lambda: len(team.asides) == 1, "the follow-up turn")

    outcome = await rig.stop_main()
    await _settled(rig)

    assert outcome.children_aborted == [writer]
    assert await _status_of(rig, handle.task_id) == AgentTaskStatus.CANCELLED
    # Stopped, not reported again: the row and the parent's transcript are as they were.
    assert await _run_record(rig, writer) == before
    assert await rig.completions_on(MAIN) == [reported]
    assert len(chat.sent) == 1
    assert rig.announce_errors == []


async def test_killing_the_parent_stops_the_follow_up_turn(
    rigs: Callable[[_Team, _Chat], _Rig],  # noqa: F811
    storage: SessionStorage,  # noqa: F811
) -> None:
    rig, team, _chat, writer, reported = await _reported_writer(rigs, storage)
    before = await _run_record(rig, writer)
    handle = await rig.runtime.send(writer, f"{ASIDE} one more thing")
    await _until(lambda: len(team.asides) == 1, "the follow-up turn")

    await rig.manager.kill_session(MAIN)
    await _settled(rig)

    assert await _status_of(rig, handle.task_id) == AgentTaskStatus.CANCELLED
    assert (await _run_record(rig, MAIN))["lifecycle"] == "closed"
    # The child's run had ended on its own: that record stays, and it is
    # closed with its parent.
    assert await _run_record(rig, writer) == {**before, "lifecycle": "closed"}
    assert await rig.completions_on(MAIN) == [reported]


async def test_subagents_steer_reaches_a_reported_subagent(
    rigs: Callable[[_Team, _Chat], _Rig],  # noqa: F811
    storage: SessionStorage,  # noqa: F811
) -> None:
    rig, team, _chat, writer, reported = await _reported_writer(rigs, storage)
    before = await _run_record(rig, writer)
    team.aside_gate.set()

    steered = await rig.main_calls_subagents("steer", writer, message=f"{ASIDE} tighten it")
    await _settled(rig)

    assert steered["status"] == "queued"
    assert await _status_of(rig, steered["task_id"]) == AgentTaskStatus.SUCCEEDED
    assert [key for key, _kind, _msg in team.asides] == [writer]
    assert await _run_record(rig, writer) == before
    assert await rig.completions_on(MAIN) == [reported]


async def test_subagents_kill_closes_an_idle_reported_subagent(
    rigs: Callable[[_Team, _Chat], _Rig],  # noqa: F811
    storage: SessionStorage,  # noqa: F811
) -> None:
    """Nothing runs on it, but it takes messages: the parent can still end it."""
    rig, team, _chat, writer, reported = await _reported_writer(rigs, storage)
    before = await _run_record(rig, writer)

    closed = await rig.main_calls_subagents("kill", writer)

    assert (closed["action"], closed["session_key"], closed["status"]) == (
        "kill",
        writer,
        "closed",
    )
    assert "already ended (status=done)" in closed["note"]
    assert await _run_record(rig, writer) == {**before, "lifecycle": "closed"}
    assert await rig.completions_on(MAIN) == [reported]
    with pytest.raises(ToolError, match="already terminated"):
        await rig.main_calls_subagents("steer", writer, message=f"{ASIDE} again")
    with pytest.raises(ToolError, match="already terminated"):
        await rig.main_calls_subagents("kill", writer)
    assert team.asides == []


async def test_subagents_kill_stops_a_follow_up_turn_and_closes_the_session(
    rigs: Callable[[_Team, _Chat], _Rig],  # noqa: F811
    storage: SessionStorage,  # noqa: F811
) -> None:
    rig, team, _chat, writer, reported = await _reported_writer(rigs, storage)
    before = await _run_record(rig, writer)
    handle = await rig.runtime.send(writer, f"{ASIDE} one more thing")
    await _until(lambda: len(team.asides) == 1, "the follow-up turn")

    killed = await rig.main_calls_subagents("kill", writer)
    await _settled(rig)

    assert killed == {"action": "kill", "session_key": writer, "status": "killed"}
    assert await _status_of(rig, handle.task_id) == AgentTaskStatus.CANCELLED
    # Closed for good; how its run ended is still on the row.
    assert await _run_record(rig, writer) == {**before, "lifecycle": "closed"}
    assert await rig.completions_on(MAIN) == [reported]

    with pytest.raises(ToolError, match="already terminated"):
        await rig.main_calls_subagents("steer", writer, message=f"{ASIDE} again")
    with pytest.raises(ToolError, match="already terminated"):
        await rig.main_calls_subagents("kill", writer)
    from agentos.session_messaging import service

    with pytest.raises(SessionNotOpenError, match="is closed and takes no new messages"):
        await service.send(
            sessions=rig.manager,
            runtime=rig.runtime,
            session_key=writer,
            message="hello",
            authority=None,
        )
    assert len(team.asides) == 1
