"""Random schedules against preempt: nothing hangs, and the queue keeps its order.

Each seed interleaves plain and preempting messages, cancels of one task, of a
queued task (``withdraw``) and of the whole session, and bare ``preempt``
calls, with random yields in between. Whatever the schedule:

* every task ends, and none in a state other than succeeded or cancelled;
* two turns of the session never run at once;
* the plain messages that ran did so in the order they were queued;
* the session still runs a message sent afterwards (its turn was not left held);
* the runtime keeps nothing about preempts once the session is idle.

A few hundred seeds keep this quick; the review that asked for the test ran
4,000 without a failure.
"""

from __future__ import annotations

import asyncio
import random
from typing import Any

import pytest

from agentos.gateway.routing import RouteEnvelope, SourceKind
from agentos.gateway.task_runtime import PREEMPT_QUEUE_MODE, TaskRuntime
from agentos.session.models import AgentTaskRecord, AgentTaskStatus

KEY = "agent:main:webchat:fuzz"
SEEDS = range(300)


class _Storage:
    def __init__(self) -> None:
        self.records: dict[str, AgentTaskRecord] = {}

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


def _envelope() -> RouteEnvelope:
    return RouteEnvelope(
        source_kind=SourceKind.SYSTEM, source_name="test", agent_id="main", session_key=KEY
    )


class _Turns:
    """The turn handler: records what ran and how many ran at once."""

    def __init__(self, rng: random.Random) -> None:
        self.rng = rng
        self.ran: list[str] = []
        self.concurrent = 0
        self.max_concurrent = 0

    async def __call__(self, run: Any) -> None:
        self.concurrent += 1
        self.max_concurrent = max(self.max_concurrent, self.concurrent)
        self.ran.append(run.message)
        try:
            await _pause(self.rng, yields=4, sleep_chance=0.3, sleep_s=0.003)
        finally:
            self.concurrent -= 1


async def _pause(rng: random.Random, *, yields: int, sleep_chance: float, sleep_s: float) -> None:
    for _ in range(rng.randint(0, yields)):
        await asyncio.sleep(0)
    if rng.random() < sleep_chance:
        await asyncio.sleep(rng.random() * sleep_s)


def _state(runtime: TaskRuntime, turns: _Turns) -> str:
    aside = {
        key: [task.message for task, _event in waiting]
        for key, waiting in runtime._stepped_aside.items()
    }
    return (
        f"ran={turns.ran} stepped_aside={aside} "
        f"preempt_pending={runtime._preempt_pending} holders={list(runtime._turn_holders)}"
    )


@pytest.mark.parametrize("seed", SEEDS)
async def test_a_random_schedule_ends_in_order_and_leaves_the_session_usable(seed: int) -> None:
    rng = random.Random(seed)
    turns = _Turns(rng)
    storage = _Storage()
    runtime = TaskRuntime(storage=storage, turn_handler=turns, cancel_grace_s=0.0)
    handles: list[tuple[str, Any]] = []
    count = 0
    for _ in range(rng.randint(3, 14)):
        op = rng.random()
        if op < 0.45:
            count += 1
            handles.append((f"m{count}", await runtime.enqueue(_envelope(), f"m{count}")))
        elif op < 0.70:
            count += 1
            handle = await runtime.enqueue(_envelope(), f"p{count}", mode=PREEMPT_QUEUE_MODE)
            handles.append((f"p{count}", handle))
        elif op < 0.85 and handles:
            _name, handle = rng.choice(handles)
            await runtime.cancel(task_id=handle.task_id, source="fuzz", reason="fuzz")
        elif op < 0.93 and handles:
            _name, handle = rng.choice(handles)
            await runtime.withdraw(handle.task_id)
        elif op < 0.96:
            await runtime.cancel(session_key=KEY, source="fuzz", reason="all")
        else:
            await runtime.preempt(KEY, source="fuzz", reason="fuzz")
        await _pause(rng, yields=3, sleep_chance=0.2, sleep_s=0.002)

    for name, handle in handles:
        try:
            await runtime.wait(handle.task_id, timeout=3)
        except TimeoutError:
            pytest.fail(f"seed {seed}: {name} never ended; {_state(runtime, turns)}")
    await asyncio.sleep(0.01)
    assert turns.max_concurrent <= 1, f"seed {seed}: two turns ran at once"

    last = await runtime.enqueue(_envelope(), "last")
    try:
        await runtime.wait(last.task_id, timeout=3)
    except TimeoutError:
        pytest.fail(f"seed {seed}: the session is stuck; {_state(runtime, turns)}")
    assert turns.ran[-1] == "last"
    assert not runtime._preempt_pending, f"seed {seed}: {_state(runtime, turns)}"
    assert not runtime._stepped_aside, f"seed {seed}: {_state(runtime, turns)}"
    assert not runtime._turn_holders, f"seed {seed}: {_state(runtime, turns)}"

    plain = [message for message in turns.ran if message.startswith("m")]
    assert plain == sorted(plain, key=lambda m: int(m[1:])), f"seed {seed}: order {turns.ran}"
    for name, handle in handles:
        status = storage.records[handle.task_id].status
        assert status in (AgentTaskStatus.SUCCEEDED, AgentTaskStatus.CANCELLED), (
            f"seed {seed}: {name} ended {status}"
        )
