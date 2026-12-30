"""Attempts of a retried child and the parent's wake, now a delivery of the shared outbox.

A spawn group's wake is a ``turn_deliveries`` row of kind ``subagent_wake``.
The rig drives the real ``TaskRuntime``, session store, completion announce
and wake outbox; only the model's part is scripted. What must hold:

* an attempt a retry replaced never wakes the parent, nor shows in a wake;
* the group's wake counts the current attempt of each child, and is neither
  fired by a replaced attempt nor left waiting for one (the retry ran in the
  same turn or in a later one, started or failed);
* a completion held while a retry starts wakes the parent exactly once when
  the retry's spawn fails, and never when it started; a replay of the
  outbox and a second announce after a restart add nothing.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest

from agentos.gateway import subagent_announce
from agentos.gateway.boot import _make_task_session_lifecycle_listener
from agentos.gateway.config import GatewayConfig
from agentos.gateway.routing import RouteEnvelope, SourceKind, tool_context_from_envelope
from agentos.gateway.subagent_wakes import (
    SubagentWakeOutbox,
    SubagentWakeWorker,
    set_wake_outbox,
    wake_idempotency_key,
)
from agentos.gateway.task_runtime import SubagentCompletionEvent, TaskRuntime
from agentos.session import attempts
from agentos.session.manager import SessionManager
from agentos.session.storage import SessionStorage
from agentos.tools.builtin import sessions as sessions_tool
from agentos.tools.builtin import spawn_retry
from agentos.tools.types import ToolError, current_tool_context

MAIN = "agent:main:webchat:attempt-wakes"


@pytest.fixture
async def storage(tmp_path: Path) -> AsyncIterator[SessionStorage]:
    store = SessionStorage(str(tmp_path / "sessions.db"))
    await store.connect()
    yield store
    await store.close()


async def _until(predicate: Callable[[], bool], what: str, timeout: float = 30.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"timed out waiting for {what}")
        await asyncio.sleep(0.01)


async def _no_events(*_args: Any) -> None:
    return None


class _Workers:
    """The model's part: the parent's wake turns are recorded; each child answers at its gate."""

    def __init__(self, manager: SessionManager) -> None:
        self.manager = manager
        self.gates: dict[str, asyncio.Event] = {}
        self.started: list[str] = []
        self.wakes: list[str] = []

    def gate(self, key: str) -> asyncio.Event:
        return self.gates.setdefault(key, asyncio.Event())

    async def __call__(self, run: Any) -> None:
        if run.session_key == MAIN:
            self.wakes.append(run.message)
            await self.manager.append_message(MAIN, role="assistant", content="noted")
            return
        self.started.append(run.session_key)
        await self.gate(run.session_key).wait()
        await self.manager.append_message(
            run.session_key, role="assistant", content=f"DONE {run.session_key}"
        )


class _Rig:
    def __init__(self, storage: SessionStorage, monkeypatch: pytest.MonkeyPatch) -> None:
        self.storage = storage
        self.manager = SessionManager(storage)
        self.workers = _Workers(self.manager)
        self.reported: list[SubagentCompletionEvent] = []
        self.outbox = SubagentWakeOutbox(storage)
        self.runtime = TaskRuntime(
            storage=storage,
            turn_handler=self.workers,
            terminal_listener=self._announce,
            lifecycle_listener=_make_task_session_lifecycle_listener(
                session_manager=self.manager, event_emitter=_no_events
            ),
            max_concurrency=8,
            max_concurrent_children=8,
            running_heartbeat_interval_s=None,
        )
        monkeypatch.setattr(sessions_tool, "_session_manager", self.manager)
        monkeypatch.setattr(sessions_tool, "_task_runtime", self.runtime)
        monkeypatch.setattr(sessions_tool, "_gateway_config", GatewayConfig())
        subagent_announce.set_background_completion_manager(None)
        set_wake_outbox(self.outbox)
        #: The parent's turn that spawns, unique per test (the group tracker is the process's).
        self.turn = f"turn-{uuid.uuid4().hex[:8]}"

    async def _announce(self, event: SubagentCompletionEvent) -> None:
        if event.parent_session_key is None:
            return
        try:
            await subagent_announce.announce_subagent_completion(
                event, session_manager=self.manager, task_runtime=self.runtime
            )
        finally:
            self.reported.append(event)

    def ended(self, key: str) -> bool:
        return any(e.child_session_key == key for e in self.reported)

    async def spawn(self, *, turn: str | None = None, **kwargs: Any) -> str:
        await self.manager.get_or_create(MAIN)
        ctx = tool_context_from_envelope(
            RouteEnvelope(
                source_kind=SourceKind.SYSTEM,
                source_name="test",
                agent_id="main",
                session_key=MAIN,
            )
        )
        ctx.task_id = turn or self.turn
        token = current_tool_context.set(ctx)
        try:
            return str(json.loads(await sessions_tool.sessions_spawn(**kwargs))["session_key"])
        finally:
            current_tool_context.reset(token)

    async def yield_turn(self, turn: str | None = None) -> None:
        """The spawning turn ends with its children out (``sessions_yield``)."""
        await subagent_announce.close_subagent_spawn_group(
            MAIN, turn or self.turn, session_manager=self.manager, task_runtime=self.runtime
        )

    async def wake_row(self, turn: str | None = None) -> dict[str, Any] | None:
        return await self.storage.get_turn_delivery(wake_idempotency_key(MAIN, turn or self.turn))

    async def woken_with(self, turn: str | None = None) -> list[str]:
        row = await self.wake_row(turn)
        assert row is not None
        return [p["child_session_key"] for p in row["payload"]["payloads"]]

    async def close(self) -> None:
        for gate in self.workers.gates.values():
            gate.set()
        set_wake_outbox(None)
        await self.runtime.shutdown()


@pytest.fixture
async def rig(storage: SessionStorage, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[_Rig]:
    the_rig = _Rig(storage, monkeypatch)
    yield the_rig
    await the_rig.close()


async def _settled() -> None:
    while spawn_retry._deliveries:
        await asyncio.gather(*spawn_retry._deliveries)


async def _quiet() -> None:
    """Long enough for an announce or a wake that should not happen to show."""
    for _ in range(20):
        await asyncio.sleep(0.01)


async def _restart_and_replay(rig: _Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """A new process: no attempt state in memory; the outbox and a sweep go again."""
    monkeypatch.setattr(attempts, "_SUPERSEDED", set())
    monkeypatch.setattr(attempts, "_RETRY_OUTCOMES", {})
    monkeypatch.setattr(attempts, "_PENDING_RETRIES", {})
    for event in list(rig.reported):
        await rig._announce(event)

    async def deliver(row: dict[str, Any], report: Any) -> None:
        await subagent_announce.deliver_pending_wake(
            row, report, task_runtime=rig.runtime, session_manager=rig.manager
        )

    await SubagentWakeWorker(rig.outbox, deliver).run_once()
    await _quiet()


async def test_a_retry_in_the_same_turn_wakes_once_with_the_current_attempt(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = await rig.spawn(task="a")
    sibling = await rig.spawn(task="b")
    await _until(lambda: first in rig.workers.started, "A to start")
    retry = await rig.spawn(retry_of=first)
    await rig.yield_turn()

    # The replaced attempt's end (its stop) neither wakes the parent nor counts.
    await _until(lambda: rig.ended(first), "A's end")
    rig.workers.gate(sibling).set()
    await _until(lambda: rig.ended(sibling), "the sibling's end")
    await _quiet()
    assert rig.workers.wakes == []
    assert (await rig.wake_row())["state"] == "awaiting"

    rig.workers.gate(retry).set()
    await _until(lambda: len(rig.workers.wakes) == 1, "the wake")
    assert sorted(await rig.woken_with()) == sorted([retry, sibling])
    assert f"DONE {first}" not in rig.workers.wakes[0]
    assert (await rig.wake_row())["state"] == "delivered"

    await _restart_and_replay(rig, monkeypatch)
    assert len(rig.workers.wakes) == 1


async def test_a_retry_from_a_later_turn_leaves_the_first_group_complete(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The group the replaced attempt was in is not left waiting for it."""
    first = await rig.spawn(task="a")
    sibling = await rig.spawn(task="b")
    await rig.yield_turn()
    rig.workers.gate(sibling).set()
    await _until(lambda: rig.ended(sibling), "the sibling's end")
    await _until(lambda: first in rig.workers.started, "A to start")

    # Another turn of the parent (its operator wrote meanwhile) retries A.
    later = f"{rig.turn}-later"
    retry = await rig.spawn(turn=later, retry_of=first)
    await rig.yield_turn(later)
    await _until(lambda: rig.ended(first), "A's end")

    # The first group now holds only the sibling, which is in: its wake goes.
    await _until(lambda: len(rig.workers.wakes) >= 1, "the first group's wake")
    assert await rig.woken_with() == [sibling]
    rig.workers.gate(retry).set()
    await _until(lambda: len(rig.workers.wakes) == 2, "the retry's wake")
    assert await rig.woken_with(later) == [retry]
    assert not any(f"DONE {first}" in wake for wake in rig.workers.wakes)

    await _restart_and_replay(rig, monkeypatch)
    assert len(rig.workers.wakes) == 2


@pytest.mark.parametrize("starts", [True, False], ids=["retry-started", "retry-failed"])
async def test_a_held_end_wakes_the_parent_once_or_never(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch, starts: bool
) -> None:
    first = await rig.spawn(task="a")
    await _until(lambda: first in rig.workers.started, "A to start")
    await rig.yield_turn()
    enqueue = rig.runtime.enqueue

    async def _a_ends_then_outcome(*args: Any, **kwargs: Any) -> Any:
        # A ends while its retry's spawn is under way: held, no wake yet.
        rig.workers.gate(first).set()
        await _until(lambda: rig.ended(first), "A's end")
        assert rig.workers.wakes == []
        if not starts:
            raise ToolError("harness unavailable")
        return await enqueue(*args, **kwargs)

    monkeypatch.setattr(rig.runtime, "enqueue", _a_ends_then_outcome)
    retry: str | None = None
    if starts:
        retry = await rig.spawn(retry_of=first)
    else:
        with pytest.raises(ToolError, match="harness unavailable"):
            await rig.spawn(retry_of=first)
    monkeypatch.setattr(rig.runtime, "enqueue", enqueue)
    await _settled()

    if starts:
        assert retry is not None
        await _quiet()
        assert rig.workers.wakes == []
        rig.workers.gate(retry).set()
        await _until(lambda: len(rig.workers.wakes) == 1, "the retry's wake")
        assert await rig.woken_with() == [retry]
    else:
        await _until(lambda: len(rig.workers.wakes) == 1, "A's wake")
        assert await rig.woken_with() == [first]
    assert (await rig.wake_row())["state"] == "delivered"

    # A restart: A's end is announced again and the outbox replays; nothing more.
    await _restart_and_replay(rig, monkeypatch)
    assert len(rig.workers.wakes) == 1


async def test_a_failed_retry_keeps_the_group_waiting_for_the_attempt_still_current(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = await rig.spawn(task="a")
    await _until(lambda: first in rig.workers.started, "A to start")
    enqueue = rig.runtime.enqueue

    async def _started_then_broken(*args: Any, **kwargs: Any) -> Any:
        await enqueue(*args, **kwargs)
        raise ToolError("failed after the child started")

    monkeypatch.setattr(rig.runtime, "enqueue", _started_then_broken)
    with pytest.raises(ToolError, match="failed after the child started"):
        await rig.spawn(retry_of=first)
    monkeypatch.setattr(rig.runtime, "enqueue", enqueue)
    await _settled()
    (left,) = [k for k in rig.workers.started if k != first]
    await rig.yield_turn()

    # The failed retry's child ends: fenced, it neither wakes nor counts.
    rig.workers.gate(left).set()
    await _until(lambda: rig.ended(left), "its end")
    await _quiet()
    assert rig.workers.wakes == []

    rig.workers.gate(first).set()
    await _until(lambda: len(rig.workers.wakes) == 1, "A's wake")
    assert await rig.woken_with() == [first]

    await _restart_and_replay(rig, monkeypatch)
    assert len(rig.workers.wakes) == 1


async def test_the_inbox_lists_each_current_attempt_once_beside_the_outbox_wake(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The finished work of a group whose wake went through the outbox, a retry in it."""
    from agentos.gateway import activity_inbox

    first = await rig.spawn(task="a")
    sibling = await rig.spawn(task="b")
    await _until(lambda: first in rig.workers.started, "A to start")
    retry = await rig.spawn(retry_of=first)
    await rig.yield_turn()
    rig.workers.gate(sibling).set()
    rig.workers.gate(retry).set()
    await _until(lambda: len(rig.workers.wakes) == 1, "the wake")
    await _until(lambda: rig.ended(first), "A's end")

    async def children() -> list[dict[str, Any]]:
        inbox = await activity_inbox.build_inbox(storage=rig.storage, scheduler=None)
        return [item for item in inbox["items"] if item["kind"] == "child"]

    listed = await children()
    assert sorted(item["sessionKey"] for item in listed) == sorted([retry, sibling])
    marked = await activity_inbox.mark_read(
        storage=rig.storage, scheduler=None, ids=[item["id"] for item in listed], all_items=False
    )
    assert marked == {"marked": 2}
    assert await children() == []

    # A restart replays the outbox and the announces: nothing comes back unread.
    await _restart_and_replay(rig, monkeypatch)
    assert len(rig.workers.wakes) == 1
    assert await children() == []


async def _recheck_done() -> None:
    while spawn_retry._releases or spawn_retry._finishes:
        await asyncio.gather(*spawn_retry._releases, *spawn_retry._finishes)
    await _settled()


@pytest.mark.parametrize("outcome", ["started", "failed", "failed-write"])
@pytest.mark.parametrize("first_ended", [True, False], ids=["a-ended", "a-running"])
async def test_a_sibling_ending_while_a_retry_starts_does_not_wake_the_group(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch, first_ended: bool, outcome: str
) -> None:
    """Item 4 of #4293: the group waits for the retry's outcome, then wakes once.

    With a failed spawn the retried attempt is the group's again, also when
    the write that takes its mark back fails.
    """
    first = await rig.spawn(task="a")
    sibling = await rig.spawn(task="b")
    await _until(lambda: {first, sibling} <= set(rig.workers.started), "both to start")
    await rig.yield_turn()
    if first_ended:
        rig.workers.gate(first).set()
        await _until(lambda: rig.ended(first), "A's end")
    enqueue, write_attempt = rig.runtime.enqueue, spawn_retry.write_attempt

    async def _write(mgr: Any, key: str, record: dict[str, Any]) -> None:
        if key == first and "superseded_by" not in record:
            raise RuntimeError("row write failed")
        await write_attempt(mgr, key, record)

    async def _sibling_ends_then_outcome(*args: Any, **kwargs: Any) -> Any:
        rig.workers.gate(sibling).set()
        await _until(lambda: rig.ended(sibling), "the sibling's end")
        assert (await rig.wake_row())["state"] == "awaiting"
        assert rig.workers.wakes == []
        assert (
            await subagent_announce.spawn_group_pending(MAIN, rig.turn, session_manager=rig.manager)
        ) == [first]
        if outcome == "started":
            return await enqueue(*args, **kwargs)
        if outcome == "failed-write":
            monkeypatch.setattr(spawn_retry, "write_attempt", _write)
        raise ToolError("harness unavailable")

    monkeypatch.setattr(rig.runtime, "enqueue", _sibling_ends_then_outcome)
    later = f"{rig.turn}-later"
    if outcome == "started":
        await rig.spawn(turn=later, retry_of=first)
    else:
        with pytest.raises(ToolError, match="harness unavailable"):
            await rig.spawn(turn=later, retry_of=first)
    monkeypatch.setattr(rig.runtime, "enqueue", enqueue)
    monkeypatch.setattr(spawn_retry, "write_attempt", write_attempt)
    await _recheck_done()

    if outcome != "started" and not first_ended:
        # Current again and still running: the group goes on waiting for it.
        assert (await rig.wake_row())["state"] == "awaiting"
        rig.workers.gate(first).set()
    await _until(lambda: len(rig.workers.wakes) == 1, "the group's wake")
    expected = [sibling] if outcome == "started" else [first, sibling]
    assert sorted(await rig.woken_with()) == sorted(expected)

    if outcome != "failed-write":
        await _restart_and_replay(rig, monkeypatch)
    assert len(rig.workers.wakes) == 1


async def test_a_retry_that_ends_before_its_spawn_returns_still_wakes_the_group(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The new attempt's own end finds the old one still counted: the recheck wakes."""
    first = await rig.spawn(task="a")
    await _until(lambda: first in rig.workers.started, "A to start")
    rig.workers.gate(first).set()
    await rig.yield_turn(f"{rig.turn}-other")
    await _until(lambda: rig.ended(first), "A's end")
    # The same turn's group, closed while the retry's spawn is still under way.
    enqueue = rig.runtime.enqueue

    async def _ends_at_once(*args: Any, **kwargs: Any) -> Any:
        handle = await enqueue(*args, **kwargs)
        await _until(lambda: len(rig.workers.started) == 2, "the retry to start")
        rig.workers.gate(rig.workers.started[-1]).set()
        await rig.yield_turn()
        await _until(lambda: rig.ended(rig.workers.started[-1]), "the retry's end")
        assert rig.workers.wakes == []
        return handle

    monkeypatch.setattr(rig.runtime, "enqueue", _ends_at_once)
    retry = await rig.spawn(retry_of=first)
    monkeypatch.setattr(rig.runtime, "enqueue", enqueue)
    await _recheck_done()
    await _until(lambda: len(rig.workers.wakes) == 1, "the wake")
    assert await rig.woken_with() == [retry]


async def test_a_claim_cancelled_while_a_sibling_ended_still_wakes_the_group(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = await rig.spawn(task="a")
    sibling = await rig.spawn(task="b")
    await _until(lambda: {first, sibling} <= set(rig.workers.started), "both to start")
    await rig.yield_turn()
    rig.workers.gate(first).set()
    await _until(lambda: rig.ended(first), "A's end")
    write_attempt = spawn_retry.write_attempt
    marked = asyncio.Event()

    async def _write(mgr: Any, key: str, record: dict[str, Any]) -> None:
        await write_attempt(mgr, key, record)
        if record.get("superseded_by"):
            marked.set()
            await asyncio.Event().wait()  # until the cancel

    monkeypatch.setattr(spawn_retry, "write_attempt", _write)
    call = asyncio.ensure_future(rig.spawn(turn=f"{rig.turn}-later", retry_of=first))
    await marked.wait()
    rig.workers.gate(sibling).set()
    await _until(lambda: rig.ended(sibling), "the sibling's end")
    assert (await rig.wake_row())["state"] == "awaiting"
    call.cancel()
    with pytest.raises(asyncio.CancelledError):
        await call
    await _recheck_done()
    await _until(lambda: len(rig.workers.wakes) == 1, "the wake")
    assert sorted(await rig.woken_with()) == sorted([first, sibling])


@pytest.mark.parametrize(
    "source,woken", [("channel_abort", False), ("queue_interrupt", True), ("preempt", True)]
)
async def test_stopping_the_turn_that_retries_drops_the_wake_that_waited_for_it(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch, source: str, woken: bool
) -> None:
    """After ``/abort`` nothing more arrives; a turn merely replaced loses no wake."""
    first = await rig.spawn(task="a")
    sibling = await rig.spawn(task="b")
    await _until(lambda: {first, sibling} <= set(rig.workers.started), "both to start")
    await rig.yield_turn()
    rig.workers.gate(first).set()
    await _until(lambda: rig.ended(first), "A's end")
    spawning = asyncio.Event()

    async def _starting(*_args: Any, **_kwargs: Any) -> Any:
        spawning.set()
        await asyncio.Event().wait()  # until the stop

    turns: list[str] = []
    workers_call = _Workers.__call__

    async def _turn(workers: _Workers, run: Any) -> None:
        if run.session_key == MAIN and run.message == "retry it":
            turns.append(run.task_id)
            monkeypatch.setattr(rig.runtime, "enqueue", _starting)
            await rig.spawn(turn=run.task_id, retry_of=first)
        await workers_call(workers, run)

    monkeypatch.setattr(_Workers, "__call__", _turn)
    enqueue = rig.runtime.enqueue
    await rig.runtime.send(MAIN, "retry it")
    await _until(spawning.is_set, "the retry to be starting")
    monkeypatch.setattr(rig.runtime, "enqueue", enqueue)
    rig.workers.gate(sibling).set()
    await _until(lambda: rig.ended(sibling), "the sibling's end")
    await rig.runtime.cancel(task_id=turns[0], source=source, reason=source)
    await rig.runtime.wait(turns[0])
    await _recheck_done()

    row = await rig.wake_row()
    if woken:
        await _until(lambda: len(rig.workers.wakes) == 1, "the wake")
        assert sorted(await rig.woken_with()) == sorted([first, sibling])
    else:
        assert (row["state"], row["reason"]) == ("dropped", "parent_aborted")
        assert rig.workers.wakes == []


async def test_a_restart_while_a_retry_starts_still_wakes_the_group_once(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The next boot releases the stranded mark and finds the group complete."""
    first = await rig.spawn(task="a")
    sibling = await rig.spawn(task="b")
    await _until(lambda: {first, sibling} <= set(rig.workers.started), "both to start")
    await rig.yield_turn()
    rig.workers.gate(first).set()
    await _until(lambda: rig.ended(first), "A's end")
    await spawn_retry.claim_retry(
        rig.manager,
        None,
        first,
        parent_session_key=MAIN,
        runtime=None,
        gateway_config=GatewayConfig(),
    )
    rig.workers.gate(sibling).set()
    await _until(lambda: rig.ended(sibling), "the sibling's end")
    assert (await rig.wake_row())["state"] == "awaiting"

    monkeypatch.setattr(attempts, "_SUPERSEDED", set())
    monkeypatch.setattr(attempts, "_RETRY_OUTCOMES", {})
    monkeypatch.setattr(attempts, "_PENDING_RETRIES", {})
    monkeypatch.setattr(subagent_announce, "_tracker", subagent_announce.SpawnGroupTracker())
    assert await spawn_retry.release_stranded_superseded_marks(rig.manager) == 1
    for _boot in range(2):
        await subagent_announce.reconcile_awaiting_wakes(
            session_manager=rig.manager, task_runtime=rig.runtime
        )
    await _until(lambda: len(rig.workers.wakes) == 1, "the wake")
    assert sorted(await rig.woken_with()) == sorted([first, sibling])


async def test_an_inline_wait_does_not_give_up_on_a_child_whose_retry_starts(rig: _Rig) -> None:
    """No run stands behind it, but it is not lost: its row keeps how it ended."""
    first = await rig.spawn(task="a")
    rig.workers.gate(first).set()
    await _until(lambda: rig.ended(first), "A's end")
    before = (await rig.manager.get_session(first)).status
    record = attempts.attempt_of((await rig.manager.get_session(first)).origin)
    assert record is not None
    attempts.retry_pending(record["id"])
    try:
        await subagent_announce._finish_lost_child(first, session_manager=rig.manager)
        assert (await rig.manager.get_session(first)).status == before
    finally:
        attempts.retry_released(record["id"])
