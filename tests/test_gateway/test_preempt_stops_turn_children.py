"""A preempted turn takes down what it started, and only that.

``TaskRuntime.preempt`` stops the turn running on a session; the subagents
that turn spawned have nobody left to answer, so they are stopped with it
(``run_abort.stop_turn_children``) and do not wake the session afterwards.
Children an earlier turn handed work to are still owed a wake and stay.
"""

from __future__ import annotations

from collections.abc import Callable

from test_nested_coordinator_wake import (  # noqa: F401 - fixtures
    MAIN,
    _Chat,
    _Rig,
    _settled,
    _specialists_working,
    _Team,
    _until,
    rigs,
    storage,
)

from agentos.gateway.run_abort import PARENT_PREEMPTED_SOURCE, stop_turn_children
from agentos.gateway.subagent_announce import _task_cancel_source
from agentos.session.manager import SessionManager
from agentos.session.storage import SessionStorage


def _wired(rig: _Rig) -> _Rig:
    """As the gateway wires it at boot."""

    async def _stop(session_key: str, task_id: str) -> list[str]:
        return await stop_turn_children(rig.runtime, rig.manager, session_key, task_id)

    rig.runtime.set_turn_children_stopper(_stop)
    rig.manager.attach_task_runtime(rig.runtime)
    return rig


async def _outcome(rig: _Rig, task_id: str) -> tuple[str, str | None]:
    record = await rig.runtime.status(task_id)
    return str(record.status), _task_cancel_source(record)


async def test_the_subagent_of_a_preempted_turn_is_stopped_and_does_not_wake_the_session(
    rigs: Callable[[_Team, _Chat], _Rig],  # noqa: F811
    storage: SessionStorage,  # noqa: F811
) -> None:
    team = _Team(
        SessionManager(storage, inject_time_prefix=False),
        {"main": ["writer"]},
        hold_after_yield=frozenset({"main"}),
    )
    chat = _Chat()
    rig = _wired(rigs(team, chat))
    first = await rig.ask("write the note")
    await _specialists_working(rig, "writer")
    writer = team.key("writer")
    (writer_run,) = await rig.runtime.list(session_key=writer)

    second = await rig.ask("drop that, do this instead", mode="preempt")
    await _until(lambda: len(team.turns_of("main")) == 2, "the replacing turn")
    await _settled(rig)

    assert await _outcome(rig, first) == ("cancelled", "preempt")
    assert await _outcome(rig, writer_run.task_id) == ("cancelled", PARENT_PREEMPTED_SOURCE)
    assert (await rig.runtime.status(second)).status == "succeeded"
    # The stopped writer's end is not a reason to run main again.
    assert len(team.turns_of("main")) == 2
    assert len(team.turns_of("writer")) == 1
    assert not rig.runtime.has_active_child_of_task(first)
    assert rig.announce_errors == []


async def test_a_subagent_an_earlier_turn_handed_work_to_keeps_working(
    rigs: Callable[[_Team, _Chat], _Rig],  # noqa: F811
    storage: SessionStorage,  # noqa: F811
) -> None:
    team = _Team(
        SessionManager(storage, inject_time_prefix=False),
        {"main": ["writer"]},
        hold_wake=frozenset({"main"}),
    )
    chat = _Chat()
    rig = _wired(rigs(team, chat))
    handed_off = await rig.ask("write the note")
    await _specialists_working(rig, "writer")
    await rig.runtime.wait(handed_off, timeout=10)
    writer = team.key("writer")
    (writer_run,) = await rig.runtime.list(session_key=writer)
    # Main's next turn is yours, and still running when the urgent one arrives.
    chatting = await rig.ask("how is it going?")
    await _until(lambda: len(team.turns_of("main")) == 2, "main's second turn")

    urgent = await rig.ask("urgent: look at this", mode="preempt")
    await rig.runtime.wait(chatting, timeout=10)

    assert await _outcome(rig, chatting) == ("cancelled", "preempt")
    # The writer belongs to the turn that handed off, not to the one stopped.
    assert rig.runtime.is_task_active(writer_run.task_id)
    assert await stop_turn_children(rig.runtime, rig.manager, MAIN, chatting) == []

    team.wake_gate.set()
    await rig.runtime.wait(urgent, timeout=10)
    team.gate.set()
    await _until(lambda: len(team.turns_of("main")) == 4, "main's wake")
    await _settled(rig)

    assert await _outcome(rig, writer_run.task_id) == ("succeeded", None)
    assert "WRITER-DONE" in team.messages_of("main")[3]
    assert rig.announce_errors == []
