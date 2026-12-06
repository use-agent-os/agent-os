"""A spawn group's wake is a delivery of the shared outbox.

* Its row is a ``turn_deliveries`` row of kind ``subagent_wake``, owed to the
  parent session.
* Wakes and the deliveries of other clients never see each other, and one
  parent's wakes do not wait for each other.
* The age limit of a wake counts from when its results were written, not from
  when the parent closed the group.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest

from agentos.gateway.subagent_wakes import (
    MAX_PENDING_AGE_S,
    SubagentWakeOutbox,
    SubagentWakeWorker,
    group_key,
    wake_idempotency_key,
)
from agentos.session.storage import SessionStorage
from agentos.session_messaging.outbox import Delivery, DurableOutbox

PARENT = "agent:main:webchat:direct:wake-parent"
TASK = "turn-1"
PAYLOADS = [{"session_key": "agent:main:subagent:a", "result": "found it"}]


class _Clock:
    def __init__(self) -> None:
        self.now = 1_700_000_000_000

    def __call__(self) -> int:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += int(seconds * 1000)


@pytest.fixture
async def storage() -> AsyncIterator[SessionStorage]:
    store = SessionStorage(":memory:")
    await store.connect()
    yield store
    await store.close()


@pytest.fixture
def clock() -> _Clock:
    return _Clock()


async def _claim(outbox: SubagentWakeOutbox, task: str = TASK) -> bool:
    return await outbox.claim(
        parent_session_key=PARENT,
        parent_task_id=task,
        message=f"results of {task}",
        provenance={"kind": "internal_system"},
        payloads=PAYLOADS,
    )


async def test_a_wake_is_a_delivery_owed_to_the_parent(
    storage: SessionStorage, clock: _Clock
) -> None:
    outbox = SubagentWakeOutbox(storage, clock=clock)

    assert await _claim(outbox) is True

    delivery = await storage.get_turn_delivery(wake_idempotency_key(PARENT, TASK))
    assert delivery is not None
    assert (delivery["kind"], delivery["state"]) == ("subagent_wake", "pending")
    assert (delivery["dest_session_key"], delivery["source_task_id"]) == (PARENT, TASK)
    assert delivery["payload"] == {
        "message": "results of turn-1",
        "provenance": {"kind": "internal_system"},
        "payloads": PAYLOADS,
    }
    # ... and nothing is written to the table the wakes used to have.
    async with storage.conn.execute("SELECT COUNT(*) FROM subagent_wakes") as cur:
        assert tuple(await cur.fetchone() or ()) == (0,)


async def test_wakes_and_other_deliveries_do_not_see_each_other(
    storage: SessionStorage, clock: _Clock
) -> None:
    outbox = SubagentWakeOutbox(storage, clock=clock)
    replies = DurableOutbox(storage, "peer_reply", clock=clock)
    # A reply to the same session, written first and still out.
    await replies.stage(
        Delivery(
            delivery_id="reply-1",
            source_session_key="agent:main:webchat:other",
            dest_session_key=PARENT,
            payload={"text": "an answer"},
        )
    )
    clock.advance(1)
    await _claim(outbox)
    outbox.release(PARENT, TASK)
    clock.advance(30)

    # The older reply does not hold the wake back, and is not a wake.
    assert [row["group_key"] for row in await outbox.due()] == [group_key(PARENT, TASK)]
    assert [row["parent_task_id"] for row in await outbox.owed(PARENT)] == [TASK]
    assert await outbox.row(parent_session_key=PARENT, parent_task_id="reply-1") is None
    assert await replies.get(wake_idempotency_key(PARENT, TASK)) is None


async def test_one_parents_wakes_do_not_wait_for_each_other(
    storage: SessionStorage, clock: _Clock
) -> None:
    outbox = SubagentWakeOutbox(storage, clock=clock)
    sent: list[str] = []

    async def deliver(row: dict[str, Any], report: Any) -> None:
        if row["parent_task_id"] == "first":
            raise RuntimeError("the runtime is draining")
        sent.append(row["parent_task_id"])
        await report(None)

    assert await _claim(outbox, "first") is True
    clock.advance(1)
    assert await _claim(outbox, "second") is True
    outbox.release(PARENT, "first")
    outbox.release(PARENT, "second")
    clock.advance(30)

    await SubagentWakeWorker(outbox, deliver).run_once()

    # The first keeps failing; the second went out all the same.
    assert sent == ["second"]
    first = await outbox.row(parent_session_key=PARENT, parent_task_id="first")
    assert first is not None and (first["state"], first["attempts"]) == ("pending", 1)


async def test_the_age_limit_counts_from_when_the_wake_was_written(
    storage: SessionStorage, clock: _Clock
) -> None:
    """Children that ran longer than the limit: one failed attempt is not the end."""
    dropped: list[tuple[str, str | None, str]] = []

    async def listener(parent: str, task: str | None, reason: str) -> None:
        dropped.append((parent, task, reason))

    outbox = SubagentWakeOutbox(storage, clock=clock, on_dropped=listener)
    await outbox.await_group(parent_session_key=PARENT, parent_task_id=TASK)
    clock.advance(MAX_PENDING_AGE_S + 60)
    assert await _claim(outbox) is True

    await outbox.failed(PARENT, TASK, "RuntimeError: the runtime is draining")

    row = await outbox.row(parent_session_key=PARENT, parent_task_id=TASK)
    assert row is not None and (row["state"], row["attempts"]) == ("pending", 1)
    assert dropped == []

    # Still not sent that long after it was written: given up on, and said so.
    clock.advance(MAX_PENDING_AGE_S + 1)
    [due] = await outbox.due()
    assert await outbox.expire(due) is True
    row = await outbox.row(parent_session_key=PARENT, parent_task_id=TASK)
    assert row is not None and (row["state"], row["reason"]) == ("dropped", "delivery_timeout")
    assert dropped == [(PARENT, TASK, "delivery_timeout")]
