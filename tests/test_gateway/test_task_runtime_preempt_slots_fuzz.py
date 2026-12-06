"""Random schedules against preempt, with fewer slots than busy sessions.

``test_task_runtime_preempt_fuzz`` has one session and a free slot for every
turn, so a turn never holds its session while it waits for a slot. Here three
sessions share one or two slots: a preempting message meets a holder that has
not started, which steps aside for it while it waits
(``TaskRuntime._acquire_slot_in_turn``). A preempt may also name the turn it
is for (``expected_task_id``), right or wrong. Whatever the schedule:

* every task ends, succeeded or cancelled;
* two turns of one session never run at once, and never more turns than slots;
* the plain messages of a session that ran did so in the order they were queued;
* a task nobody cancelled or withdrew did run, or a preempt stopped it once
  it was running (a preempt never stops a turn that has not started);
* every session still runs a message sent afterwards, and the runtime keeps
  nothing about preempts, holders or slots once all are idle.
"""

from __future__ import annotations

import asyncio
import random
from typing import Any

import pytest

from agentos.gateway.routing import RouteEnvelope, SourceKind
from agentos.gateway.task_runtime import PREEMPT_CANCEL_SOURCE, PREEMPT_QUEUE_MODE, TaskRuntime
from agentos.session.models import AgentTaskRecord, AgentTaskStatus

KEYS = ["agent:main:webchat:f1", "agent:main:webchat:f2", "agent:main:webchat:f3"]
SEEDS = range(300)


class _Storage:
    def __init__(self) -> None:
        self.records: dict[str, AgentTaskRecord] = {}
        self.marked_running: set[str] = set()

    async def create_agent_task(self, record: AgentTaskRecord) -> None:
        self.records[record.task_id] = record

    async def get_agent_task(self, task_id: str) -> Any:
        return self.records.get(task_id)

    async def list_agent_tasks(self, **_: Any) -> list[Any]:
        return list(self.records.values())

    async def update_agent_task(self, task_id: str, **fields: Any) -> None:
        record = self.records.get(task_id)
        if fields.get("status") == AgentTaskStatus.RUNNING:
            self.marked_running.add(task_id)
        if record is not None:
            for key, value in fields.items():
                setattr(record, key, value)


def _envelope(session_key: str) -> RouteEnvelope:
    return RouteEnvelope(
        source_kind=SourceKind.SYSTEM, source_name="test", agent_id="main", session_key=session_key
    )


class _Turns:
    """The turn handler: what ran, and how many ran at once (per session, in all)."""

    def __init__(self, rng: random.Random) -> None:
        self.rng = rng
        self.ran: list[tuple[str, str]] = []
        self.live: dict[str, int] = {}
        self.total = 0
        self.most_at_once = 0
        self.most_on_a_session = 0

    async def __call__(self, run: Any) -> None:
        key = run.envelope.session_key
        self.live[key] = self.live.get(key, 0) + 1
        self.total += 1
        self.most_at_once = max(self.most_at_once, self.total)
        self.most_on_a_session = max(self.most_on_a_session, self.live[key])
        self.ran.append((key, run.message))
        try:
            for _ in range(self.rng.randint(0, 4)):
                await asyncio.sleep(0)
            if self.rng.random() < 0.4:
                await asyncio.sleep(self.rng.random() * 0.003)
        finally:
            self.live[key] -= 1
            self.total -= 1


@pytest.mark.parametrize("seed", SEEDS)
async def test_a_random_schedule_with_few_slots_ends_in_order_and_leaks_nothing(
    seed: int,
) -> None:
    rng = random.Random(seed)
    turns = _Turns(rng)
    storage = _Storage()
    slots = rng.choice([1, 1, 2])
    runtime = TaskRuntime(
        storage=storage, turn_handler=turns, cancel_grace_s=0.0, max_concurrency=slots
    )
    sent: list[dict[str, Any]] = []
    count = 0
    for _ in range(rng.randint(4, 18)):
        key = rng.choice(KEYS)
        op = rng.random()
        if op < 0.45:
            count += 1
            handle = await runtime.enqueue(_envelope(key), f"m{count}")
            sent.append({"name": f"m{count}", "handle": handle, "key": key, "hit": False})
        elif op < 0.75:
            count += 1
            expected: str | None = None
            if rng.random() < 0.3:
                # For one turn only: the one running now, or one long gone.
                holder = runtime._turn_holders.get(key)
                expected = holder.task_id if holder is not None and rng.random() < 0.6 else "t-gone"
            handle = await runtime.enqueue(
                _envelope(key),
                f"p{count}",
                mode=PREEMPT_QUEUE_MODE,
                expected_running_task_id=expected,
            )
            sent.append({"name": f"p{count}", "handle": handle, "key": key, "hit": False})
        elif op < 0.83 and sent:
            entry = rng.choice(sent)
            entry["hit"] = True
            await runtime.cancel(task_id=entry["handle"].task_id, source="fuzz", reason="fuzz")
        elif op < 0.90 and sent:
            entry = rng.choice(sent)
            entry["hit"] = True
            await runtime.withdraw(entry["handle"].task_id)
        elif op < 0.93:
            for entry in sent:
                if entry["key"] == key:
                    entry["hit"] = True
            await runtime.cancel(session_key=key, source="fuzz", reason="all")
        else:
            # A bare stop takes down whatever turn runs there.
            for entry in sent:
                if entry["key"] == key:
                    entry["hit"] = True
            await runtime.preempt(key)
        for _ in range(rng.randint(0, 3)):
            await asyncio.sleep(0)
        if rng.random() < 0.2:
            await asyncio.sleep(rng.random() * 0.002)

    for entry in sent:
        try:
            await runtime.wait(entry["handle"].task_id, timeout=3)
        except TimeoutError:
            pytest.fail(f"seed {seed}: {entry['name']} never ended; ran={turns.ran}")
    await asyncio.sleep(0.01)
    assert turns.most_on_a_session <= 1, f"seed {seed}: two turns of one session at once"
    assert turns.most_at_once <= slots, f"seed {seed}: {turns.most_at_once} turns, {slots} slots"
    for key in KEYS:
        last = await runtime.enqueue(_envelope(key), "last")
        try:
            await runtime.wait(last.task_id, timeout=3)
        except TimeoutError:
            pytest.fail(f"seed {seed}: {key} is stuck; ran={turns.ran}")
    assert not runtime._preempt_pending, seed
    assert not runtime._stepped_aside, seed
    assert not runtime._turn_holders, seed
    assert runtime._global_in_flight == 0, f"seed {seed}: {runtime._global_in_flight} slots held"
    ran = set(turns.ran)
    marked_running = storage.marked_running
    for key in KEYS:
        plain = [name for where, name in turns.ran if where == key and name.startswith("m")]
        assert plain == sorted(plain, key=lambda name: int(name[1:])), (seed, turns.ran)
    for entry in sent:
        record = storage.records[entry["handle"].task_id]
        assert record.status in (AgentTaskStatus.SUCCEEDED, AgentTaskStatus.CANCELLED), (
            seed,
            entry["name"],
            record.status,
        )
        if entry["hit"] or (entry["key"], entry["name"]) in ran:
            continue
        # It never reached its handler and nobody cancelled or withdrew it:
        # then a preempt stopped it, after it was marked running.
        details = record.details if isinstance(record.details, dict) else {}
        source = (details.get("cancellation") or {}).get("source")
        assert record.status == AgentTaskStatus.CANCELLED and source == PREEMPT_CANCEL_SOURCE, (
            f"seed {seed}: {entry['name']} never ran and nobody cancelled it"
            f" ({record.status}, source={source}, slots={slots})"
        )
        assert entry["handle"].task_id in marked_running, (
            f"seed {seed}: {entry['name']} was stopped by a preempt before it was running"
        )
