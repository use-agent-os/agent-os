"""``TaskRuntime.preempt`` and the ``preempt`` queue mode.

A preempting turn stops the turn running on its session and runs next. The
turns already queued are not cancelled (``interrupt`` cancels them) and run
afterwards in the order they were queued, whoever sent them and whenever the
preempting turn arrived.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.engine.turn_progress import current_turn_stop_signal
from agentos.gateway.routing import RouteEnvelope, SourceKind
from agentos.gateway.task_runtime import (
    PREEMPT_CANCEL_SOURCE,
    PREEMPT_QUEUE_MODE,
    TaskRuntime,
)
from agentos.session.models import AgentTaskRecord, AgentTaskStatus

KEY = "agent:main:webchat:preempt"
OTHER = "agent:main:webchat:other"


@dataclass
class _Storage:
    records: dict

    async def create_agent_task(self, record: AgentTaskRecord) -> None:
        self.records[record.task_id] = record

    async def get_agent_task(self, task_id: str) -> Any:
        return self.records.get(task_id)

    async def list_agent_tasks(self, **_: Any) -> list[Any]:
        return list(self.records.values())

    async def update_agent_task(self, task_id: str, **fields: Any) -> None:
        record = self.records.get(task_id)
        if record is not None:
            for key, value in fields.items():
                setattr(record, key, value)


def _envelope(sender: str = "test", session_key: str = KEY) -> RouteEnvelope:
    return RouteEnvelope(
        source_kind=SourceKind.SYSTEM, source_name=sender, agent_id="main", session_key=session_key
    )


class _Turns:
    """The turn handler: records what ran, in order. ``first`` runs until told."""

    def __init__(self, *, accepts_abort: bool = False, in_tool_batch: bool = False) -> None:
        self.ran: list[str] = []
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.hold: set[str] = {"first"}
        self.held = asyncio.Event()
        self.accepts_abort = accepts_abort
        self.in_tool_batch = in_tool_batch
        self.stopped_on_its_own = False
        self.hard_cancelled = False
        #: Keep the turn after it was told to stop, until ``let_go``.
        self.cling = False
        self.let_go = asyncio.Event()

    async def __call__(self, run: Any) -> None:
        self.ran.append(run.message)
        if run.message not in self.hold:
            return
        signal = current_turn_stop_signal()
        assert signal is not None
        signal.accepts_abort = self.accepts_abort
        signal.in_tool_batch = self.in_tool_batch
        if run.message == "first":
            self.started.set()
        else:
            self.held.set()
        try:
            if self.accepts_abort and not self.in_tool_batch:
                waits = [
                    asyncio.ensure_future(signal.wait_abort()),
                    asyncio.ensure_future(self.release.wait()),
                ]
                try:
                    await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    for wait in waits:
                        wait.cancel()
                self.stopped_on_its_own = signal.aborted
            else:
                await self.release.wait()
        except asyncio.CancelledError:
            self.hard_cancelled = True
            if self.cling:
                await self.let_go.wait()
            raise


def _runtime(turns: _Turns, **kwargs: Any) -> tuple[TaskRuntime, _Storage]:
    storage = _Storage({})
    kwargs.setdefault("cancel_grace_s", 5.0)
    return TaskRuntime(storage=storage, turn_handler=turns, **kwargs), storage


async def _running_first(runtime: TaskRuntime, turns: _Turns) -> Any:
    handle = await runtime.enqueue(_envelope(), "first")
    await asyncio.wait_for(turns.started.wait(), timeout=2)
    return handle


async def _all_done(runtime: TaskRuntime, *handles: Any) -> None:
    for handle in handles:
        await runtime.wait(handle.task_id, timeout=3)


async def test_a_preempting_turn_runs_next_and_the_queue_keeps_its_order() -> None:
    turns = _Turns()
    runtime, storage = _runtime(turns)
    first = await _running_first(runtime, turns)
    queued = [
        await runtime.enqueue(_envelope(sender), text)
        for sender, text in (("alice", "a"), ("bob", "b"), ("carol", "c"))
    ]

    urgent = await runtime.enqueue(_envelope("dave"), "urgent", mode=PREEMPT_QUEUE_MODE)
    await _all_done(runtime, first, urgent, *queued)

    assert turns.ran == ["first", "urgent", "a", "b", "c"]
    stopped = storage.records[first.task_id]
    assert stopped.status == AgentTaskStatus.CANCELLED
    assert stopped.details["cancellation"] == {
        "source": PREEMPT_CANCEL_SOURCE,
        "reason": f"preempted_by:{urgent.task_id}",
    }
    for handle in (urgent, *queued):
        assert storage.records[handle.task_id].status == AgentTaskStatus.SUCCEEDED
    assert storage.records[urgent.task_id].queue_mode == "preempt"
    # Nothing is left behind for the session.
    assert runtime._turn_holders == {}
    assert runtime._preempt_pending == {}
    assert runtime._stepped_aside == {}
    assert runtime._stepped_aside_locks == {}


async def test_a_message_queued_behind_the_preempting_turn_does_not_overtake_the_queue() -> None:
    """It arrives while the stopped turn is still unwinding, before anyone stepped aside."""
    turns = _Turns()
    turns.cling = True
    runtime, _storage = _runtime(turns)
    first = await _running_first(runtime, turns)
    a = await runtime.enqueue(_envelope("alice"), "a")
    b = await runtime.enqueue(_envelope("bob"), "b")

    urgent = await runtime.enqueue(_envelope("dave"), "urgent", mode=PREEMPT_QUEUE_MODE)
    late = await runtime.enqueue(_envelope("erin"), "late")
    assert turns.ran == ["first"]  # the stopped turn still holds the session
    turns.let_go.set()
    await _all_done(runtime, first, urgent, a, b, late)

    assert turns.ran == ["first", "urgent", "a", "b", "late"]


async def test_a_message_queued_while_the_preempting_turn_runs_waits_its_turn() -> None:
    turns = _Turns()
    turns.hold.add("urgent")
    runtime, _storage = _runtime(turns)
    first = await _running_first(runtime, turns)
    a = await runtime.enqueue(_envelope("alice"), "a")

    urgent = await runtime.enqueue(_envelope("dave"), "urgent", mode=PREEMPT_QUEUE_MODE)
    await asyncio.wait_for(turns.held.wait(), timeout=2)
    late = await runtime.enqueue(_envelope("erin"), "late")
    turns.release.set()
    await _all_done(runtime, first, urgent, a, late)

    assert turns.ran == ["first", "urgent", "a", "late"]


async def test_two_preempting_turns_run_in_the_order_they_arrived() -> None:
    turns = _Turns()
    turns.cling = True
    runtime, storage = _runtime(turns)
    first = await _running_first(runtime, turns)
    a = await runtime.enqueue(_envelope("alice"), "a")

    one = await runtime.enqueue(_envelope("dave"), "urgent-1", mode=PREEMPT_QUEUE_MODE)
    two = await runtime.enqueue(_envelope("erin"), "urgent-2", mode=PREEMPT_QUEUE_MODE)
    turns.let_go.set()
    await _all_done(runtime, first, one, two, a)

    assert turns.ran == ["first", "urgent-1", "urgent-2", "a"]
    # The second found the first already stopped; it did not stop the first preempting turn.
    assert storage.records[one.task_id].status == AgentTaskStatus.SUCCEEDED
    assert runtime._stepped_aside == {} and runtime._preempt_pending == {}


async def test_a_preempting_turn_stops_a_running_preempting_turn() -> None:
    turns = _Turns()
    turns.hold.add("urgent-1")
    runtime, storage = _runtime(turns)
    first = await _running_first(runtime, turns)
    a = await runtime.enqueue(_envelope("alice"), "a")
    one = await runtime.enqueue(_envelope("dave"), "urgent-1", mode=PREEMPT_QUEUE_MODE)
    await asyncio.wait_for(turns.held.wait(), timeout=2)

    two = await runtime.enqueue(_envelope("erin"), "urgent-2", mode=PREEMPT_QUEUE_MODE)
    await _all_done(runtime, first, one, two, a)

    assert turns.ran == ["first", "urgent-1", "urgent-2", "a"]
    assert storage.records[one.task_id].status == AgentTaskStatus.CANCELLED
    assert storage.records[one.task_id].details["cancellation"]["reason"] == (
        f"preempted_by:{two.task_id}"
    )


async def test_a_turn_between_steps_is_asked_to_stop_first() -> None:
    turns = _Turns(accepts_abort=True)
    runtime, storage = _runtime(turns)
    first = await _running_first(runtime, turns)

    urgent = await runtime.enqueue(_envelope("dave"), "urgent", mode=PREEMPT_QUEUE_MODE)
    await _all_done(runtime, first, urgent)

    assert turns.stopped_on_its_own is True
    assert turns.hard_cancelled is False
    assert storage.records[first.task_id].status == AgentTaskStatus.CANCELLED
    assert turns.ran == ["first", "urgent"]


async def test_a_turn_inside_a_tool_batch_is_cancelled_at_once() -> None:
    turns = _Turns(accepts_abort=True, in_tool_batch=True)
    runtime, storage = _runtime(turns)
    first = await _running_first(runtime, turns)
    a = await runtime.enqueue(_envelope("alice"), "a")

    urgent = await runtime.enqueue(_envelope("dave"), "urgent", mode=PREEMPT_QUEUE_MODE)
    await _all_done(runtime, first, urgent, a)

    assert turns.hard_cancelled is True
    assert storage.records[first.task_id].status == AgentTaskStatus.CANCELLED
    assert turns.ran == ["first", "urgent", "a"]


async def test_preempting_an_idle_session_just_runs_the_turn() -> None:
    turns = _Turns()
    stopped: list[tuple[str, str]] = []

    async def _stopper(session_key: str, task_id: str) -> list[str]:
        stopped.append((session_key, task_id))
        return []

    runtime, storage = _runtime(turns)
    runtime.set_turn_children_stopper(_stopper)

    assert await runtime.preempt(KEY) is None
    urgent = await runtime.enqueue(_envelope("dave"), "urgent", mode=PREEMPT_QUEUE_MODE)
    await _all_done(runtime, urgent)

    assert turns.ran == ["urgent"]
    assert storage.records[urgent.task_id].status == AgentTaskStatus.SUCCEEDED
    assert stopped == []
    assert runtime._preempt_pending == {}


async def test_preempt_stops_only_the_running_turn() -> None:
    turns = _Turns()
    runtime, storage = _runtime(turns)
    first = await _running_first(runtime, turns)
    a = await runtime.enqueue(_envelope("alice"), "a")
    b = await runtime.enqueue(_envelope("bob"), "b")

    assert await runtime.preempt(KEY, source="operator", reason="make room") == first.task_id
    await _all_done(runtime, first, a, b)

    assert turns.ran == ["first", "a", "b"]
    assert storage.records[first.task_id].details["cancellation"] == {
        "source": "operator",
        "reason": "make_room",
    }
    assert storage.records[a.task_id].status == AgentTaskStatus.SUCCEEDED
    assert storage.records[b.task_id].status == AgentTaskStatus.SUCCEEDED


async def test_preempt_leaves_other_sessions_alone() -> None:
    turns = _Turns()
    turns.hold.add("elsewhere")
    runtime, storage = _runtime(turns)
    first = await _running_first(runtime, turns)
    elsewhere = await runtime.enqueue(_envelope(session_key=OTHER), "elsewhere")
    await asyncio.wait_for(turns.held.wait(), timeout=2)

    urgent = await runtime.enqueue(_envelope("dave"), "urgent", mode=PREEMPT_QUEUE_MODE)
    await _all_done(runtime, first, urgent)

    assert runtime.is_task_active(elsewhere.task_id)
    turns.release.set()
    await _all_done(runtime, elsewhere)
    assert storage.records[elsewhere.task_id].status == AgentTaskStatus.SUCCEEDED


async def test_the_children_of_the_stopped_turn_are_stopped_with_it() -> None:
    turns = _Turns()
    stopped: list[tuple[str, str]] = []

    async def _stopper(session_key: str, task_id: str) -> list[str]:
        stopped.append((session_key, task_id))
        return []

    runtime, _storage = _runtime(turns)
    runtime.set_turn_children_stopper(_stopper)
    first = await _running_first(runtime, turns)

    urgent = await runtime.enqueue(_envelope("dave"), "urgent", mode=PREEMPT_QUEUE_MODE)
    await _all_done(runtime, first, urgent)

    assert stopped == [(KEY, first.task_id)]


async def test_a_failing_children_stopper_does_not_keep_the_turn_from_being_replaced() -> None:
    turns = _Turns()

    async def _stopper(session_key: str, task_id: str) -> list[str]:
        raise RuntimeError("could not reach the children")

    runtime, _storage = _runtime(turns)
    runtime.set_turn_children_stopper(_stopper)
    first = await _running_first(runtime, turns)

    urgent = await runtime.enqueue(_envelope("dave"), "urgent", mode=PREEMPT_QUEUE_MODE)
    await _all_done(runtime, first, urgent)

    assert turns.ran == ["first", "urgent"]


async def test_a_preempting_turn_cancelled_before_it_runs_does_not_strand_the_queue() -> None:
    turns = _Turns()
    turns.cling = True
    runtime, storage = _runtime(turns)
    first = await _running_first(runtime, turns)
    a = await runtime.enqueue(_envelope("alice"), "a")
    b = await runtime.enqueue(_envelope("bob"), "b")
    urgent = await runtime.enqueue(_envelope("dave"), "urgent", mode=PREEMPT_QUEUE_MODE)

    assert await runtime.cancel(task_id=urgent.task_id, source="user") == 1
    turns.let_go.set()
    await _all_done(runtime, first, urgent, a, b)

    assert turns.ran == ["first", "a", "b"]
    assert storage.records[urgent.task_id].status == AgentTaskStatus.CANCELLED
    assert runtime._preempt_pending == {} and runtime._stepped_aside == {}


async def test_tasks_that_stepped_aside_resume_when_the_preempting_turn_never_comes() -> None:
    """The preempting task ends without running while the session's turn is free."""
    turns = _Turns()
    runtime, _storage = _runtime(turns)
    first = await _running_first(runtime, turns)
    a = await runtime.enqueue(_envelope("alice"), "a")
    b = await runtime.enqueue(_envelope("bob"), "b")
    # A preempting task the queue is told to wait for, which never takes the turn.
    runtime._preempt_pending[KEY] = {"ghost"}
    turns.release.set()
    await runtime.wait(first.task_id, timeout=3)
    for _ in range(20):
        await asyncio.sleep(0)
    assert turns.ran == ["first"]
    assert [task.message for task, _ in runtime._stepped_aside[KEY]] == ["a", "b"]

    runtime._clear_preempt_pending(SimpleNamespace(task_id="ghost", envelope=_envelope()))
    await _all_done(runtime, a, b)

    assert turns.ran == ["first", "a", "b"]
    assert runtime._stepped_aside == {} and runtime._stepped_aside_locks == {}


async def test_a_task_cancelled_while_it_stands_aside_leaves_the_line() -> None:
    turns = _Turns()
    runtime, storage = _runtime(turns)
    first = await _running_first(runtime, turns)
    a = await runtime.enqueue(_envelope("alice"), "a")
    b = await runtime.enqueue(_envelope("bob"), "b")
    runtime._preempt_pending[KEY] = {"ghost"}
    turns.release.set()
    await runtime.wait(first.task_id, timeout=3)
    for _ in range(20):
        await asyncio.sleep(0)

    await runtime.cancel(task_id=a.task_id, source="user")
    await runtime.wait(a.task_id, timeout=3)
    assert [task.message for task, _ in runtime._stepped_aside[KEY]] == ["b"]
    runtime._clear_preempt_pending(SimpleNamespace(task_id="ghost", envelope=_envelope()))
    await _all_done(runtime, b)

    assert turns.ran == ["first", "b"]
    assert storage.records[a.task_id].status == AgentTaskStatus.CANCELLED


async def test_interrupt_still_cancels_the_queue() -> None:
    turns = _Turns()
    runtime, storage = _runtime(turns)
    first = await _running_first(runtime, turns)
    a = await runtime.enqueue(_envelope("alice"), "a")

    replacement = await runtime.enqueue(_envelope("dave"), "instead", mode="interrupt")
    await _all_done(runtime, first, a, replacement)

    assert turns.ran == ["first", "instead"]
    assert storage.records[a.task_id].status == AgentTaskStatus.CANCELLED
    assert storage.records[first.task_id].details["cancellation"]["source"] == "queue_interrupt"


@pytest.mark.parametrize("count", [1, 5])
async def test_without_a_preempting_turn_the_queue_runs_in_order(count: int) -> None:
    turns = _Turns()
    runtime, _storage = _runtime(turns)
    first = await _running_first(runtime, turns)
    queued = [await runtime.enqueue(_envelope(), f"m{index}") for index in range(count)]
    turns.release.set()
    await _all_done(runtime, first, *queued)

    assert turns.ran == ["first", *(f"m{index}" for index in range(count))]
    assert runtime._turn_holders == {} and runtime._stepped_aside == {}
