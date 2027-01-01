"""A wake is either sent or given up on, never both and never neither.

The outbox worker gives a pending wake up by age, and takes a hand-off over
that has had no outcome for long. The hand-off it does this to may still be
alive: it waits for the parent's turn, or is just being enqueued (a computer
that slept in between makes either look old at once).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.gateway import subagent_announce
from agentos.gateway.background_completion import BackgroundCompletionManager
from agentos.gateway.subagent_announce import _send_parent_wake, _tracker
from agentos.gateway.subagent_wakes import (
    CLAIM_LEASE_S,
    IN_FLIGHT_STALE_S,
    MAX_PENDING_AGE_S,
    SubagentWakeOutbox,
    SubagentWakeWorker,
    group_key,
    set_wake_outbox,
)
from agentos.session.storage import SessionStorage
from tests.test_gateway.wake_rows import wake_row

PARENT = "agent:main:webchat:give-up-parent"
TASK = "task-give-up-parent"
PAYLOADS = [
    {
        "type": "subagent_completion",
        "child_session_key": "agent:main:subagent:g1",
        "task_id": "task-g1",
        "status": "succeeded",
        "terminal_reason": "done",
        "parent_task_id": TASK,
        "result": "child result",
    }
]


class _Clock:
    def __init__(self) -> None:
        self.now = 1_000_000

    def __call__(self) -> int:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += int(seconds * 1000)


class _Runtime:
    """The parent's turn ends, and a send goes through, when the test says so."""

    def __init__(self) -> None:
        self.parent_ended = asyncio.Event()
        self.sending = asyncio.Event()
        self.accept = asyncio.Event()
        self.accept.set()
        self.failures = 0
        self.sent: list[str] = []

    async def wait(self, task_id: str) -> Any:
        if task_id == TASK:
            await self.parent_ended.wait()
        return SimpleNamespace(status="succeeded", task_id=task_id)

    async def send(self, session_key: str, message: str, **_: Any) -> Any:
        self.sending.set()
        await self.accept.wait()
        if self.failures:
            self.failures -= 1
            raise RuntimeError("task runtime is draining")
        self.sent.append(session_key)
        return SimpleNamespace(task_id=f"wake-{len(self.sent)}")


@pytest.fixture
async def storage() -> AsyncIterator[SessionStorage]:
    store = SessionStorage(":memory:")
    await store.connect()
    yield store
    await store.close()


class _Gateway:
    def __init__(self, storage: SessionStorage) -> None:
        self.storage = storage
        self.clock = _Clock()
        self.runtime = _Runtime()
        self.given_up: list[str] = []
        self.manager = BackgroundCompletionManager(session_manager=SimpleNamespace())
        self.outbox = SubagentWakeOutbox(storage, clock=self.clock, on_dropped=self._on_dropped)
        self.worker = SubagentWakeWorker(self.outbox, self._deliver)

    async def _on_dropped(self, _parent: str, _task: str | None, reason: str) -> None:
        self.given_up.append(reason)

    async def _deliver(self, row: dict[str, Any], report: Any) -> None:
        await subagent_announce.deliver_pending_wake(row, report, task_runtime=self.runtime)

    async def wake(self) -> None:
        await _send_parent_wake(
            PARENT,
            TASK,
            PAYLOADS,
            task_runtime=self.runtime,
            completion_manager=self.manager,
        )

    async def state(self) -> str:
        row = await wake_row(self.storage, group_key(PARENT, TASK))
        assert row is not None
        return str(row["state"])


@pytest.fixture
async def gateway(storage: SessionStorage) -> AsyncIterator[_Gateway]:
    _tracker.evict(PARENT)
    gw = _Gateway(storage)
    set_wake_outbox(gw.outbox)
    subagent_announce.set_background_completion_manager(gw.manager)
    yield gw
    gw.runtime.parent_ended.set()
    gw.runtime.accept.set()
    await gw.manager.close(timeout=5)
    set_wake_outbox(None)
    subagent_announce.set_background_completion_manager(None)
    _tracker.evict(PARENT)


async def test_a_wake_being_enqueued_is_not_given_up_on(gateway: _Gateway) -> None:
    gateway.runtime.accept.clear()
    gateway.runtime.parent_ended.set()
    await gateway.wake()
    await asyncio.wait_for(gateway.runtime.sending.wait(), timeout=5)

    gateway.clock.advance(MAX_PENDING_AGE_S + 1)
    await gateway.worker.run_once()
    gateway.runtime.accept.set()
    await gateway.manager.drain(timeout=5)

    assert gateway.runtime.sent == [PARENT]
    assert gateway.given_up == []
    assert await gateway.state() == "delivered"


async def test_a_wake_given_up_on_is_not_enqueued_later(gateway: _Gateway) -> None:
    await gateway.wake()  # waits for the parent's turn

    gateway.clock.advance(MAX_PENDING_AGE_S + 1)
    await gateway.worker.run_once()
    gateway.runtime.parent_ended.set()
    await gateway.manager.drain(timeout=5)

    assert gateway.given_up == ["delivery_timeout"]
    assert gateway.runtime.sent == []
    assert await gateway.state() == "dropped"


async def test_a_hand_off_taken_over_while_it_waits_still_wakes_the_parent(
    gateway: _Gateway,
) -> None:
    await gateway.wake()  # waits for the parent's turn

    gateway.clock.advance(IN_FLIGHT_STALE_S + 1)
    await gateway.worker.run_once()
    assert await gateway.state() == "pending"
    gateway.runtime.parent_ended.set()
    await gateway.manager.drain(timeout=5)

    assert gateway.runtime.sent == [PARENT]
    assert gateway.given_up == []
    assert await gateway.state() == "delivered"


async def test_a_taken_over_hand_off_that_fails_is_retried_with_the_usual_backoff(
    gateway: _Gateway,
) -> None:
    gateway.runtime.failures = 1
    await gateway.wake()
    gateway.clock.advance(IN_FLIGHT_STALE_S + 1)
    await gateway.worker.run_once()
    gateway.runtime.parent_ended.set()
    await gateway.manager.drain(timeout=5)
    assert gateway.runtime.sent == []
    assert await gateway.state() == "pending"

    gateway.clock.advance(CLAIM_LEASE_S)
    assert await gateway.worker.run_once() == 1
    await gateway.manager.drain(timeout=5)

    assert gateway.runtime.sent == [PARENT]
    assert await gateway.state() == "delivered"
