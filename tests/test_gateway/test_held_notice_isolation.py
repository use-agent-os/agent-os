"""Held completion notices do not outlive the test that held them.

``gateway.subagent_announce`` holds a child's completion notice while the turn
that spawned it still runs, and sends it from a task of its own once that turn
ended. Both the notices and those tasks live in module globals, so they are
one process-wide state for every test in a worker.

* ``drain_held_notices`` is how a test waits for the notices that are on their
  way, instead of looking at the chat before the watcher got to run;
* ``reset_held_notices`` forgets what a test left behind, also when the event
  loop the watcher ran on is closed already;
* ``tests/conftest.py`` calls it around every test.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from agentos.gateway import subagent_announce
from agentos.gateway.subagent_announce import (
    _notify_parent_chat,
    drain_held_notices,
    reset_held_notices,
    spawned_more_work,
)

PARENT = "agent:main:main"


class _Adapter:
    def __init__(self) -> None:
        self.sent: list[Any] = []

    async def send(self, message: Any) -> None:
        self.sent.append(message)


class _Runtime:
    """A runtime whose turn *task_id* runs until ``turn_ended`` is set."""

    def __init__(self) -> None:
        self.turn_ended = asyncio.Event()

    def is_task_active(self, task_id: str) -> bool:
        return not self.turn_ended.is_set()

    def has_active_child_of_task(self, task_id: str) -> bool:
        return False

    async def wait(self, task_id: str) -> Any:
        await self.turn_ended.wait()
        return SimpleNamespace(status="succeeded")


def _parent() -> Any:
    return SimpleNamespace(
        session_id="s1", last_channel="tg", last_to="4242", last_thread_id=None, origin=None
    )


async def _hold(task_id: str, runtime: _Runtime, adapter: _Adapter) -> None:
    """A child of turn *task_id* ends while that turn still runs: its notice is held."""
    parent = _parent()

    class _Sessions:
        async def get_session(self, session_key: str) -> Any:
            return parent

    await _notify_parent_chat(
        {
            "parent_session_key": PARENT,
            "parent_task_id": task_id,
            "child_session_key": "agent:main:child",
            "status": "succeeded",
            "result": {"text": "ok"},
        },
        cancel_source=None,
        parent_session_id="s1",
        route=(parent.last_channel, parent.last_to, parent.last_thread_id),
        channel_manager=SimpleNamespace(get=lambda name: adapter),
        session_manager=_Sessions(),
        task_runtime=runtime,
    )


async def _is_held(task_id: str) -> bool:
    """Whether a notice is held for turn *task_id*, as the gateway asks it."""
    return await spawned_more_work(
        PARENT, task_id, task_runtime=SimpleNamespace(), session_manager=None
    )


async def test_drain_waits_for_the_notice_the_ended_turn_releases() -> None:
    runtime, adapter = _Runtime(), _Adapter()
    await _hold("t-drain", runtime, adapter)
    assert await _is_held("t-drain")

    draining = asyncio.create_task(drain_held_notices())
    for _ in range(5):
        await asyncio.sleep(0)
    # The turn still runs: the notice is held, and the drain waits with it.
    assert not draining.done()
    assert adapter.sent == []

    runtime.turn_ended.set()
    assert await draining is True
    # Sent by the time the drain returns: nothing is left to wait for.
    assert len(adapter.sent) == 1
    assert not await _is_held("t-drain")


async def test_drain_with_nothing_held_returns_at_once() -> None:
    assert await drain_held_notices(timeout=0) is True


async def test_drain_gives_up_at_its_timeout_and_reset_drops_the_notice() -> None:
    runtime, adapter = _Runtime(), _Adapter()
    await _hold("t-reset", runtime, adapter)

    assert await drain_held_notices(timeout=0) is False
    assert await _is_held("t-reset")

    reset_held_notices()
    assert not await _is_held("t-reset")
    # Its watcher was stopped: the turn's end sends nothing any more.
    runtime.turn_ended.set()
    assert await drain_held_notices(timeout=0) is True
    for _ in range(5):
        await asyncio.sleep(0)
    assert adapter.sent == []


def _hold_on_a_loop_that_closes(task_id: str) -> None:
    """Hold a notice on an event loop of its own and close it under the watcher.

    What a test leaves behind when its loop is closed without cancelling the
    tasks on it (``loop.close()`` after ``run_until_complete``).
    """
    before = set(subagent_announce._notice_watchers)
    loop = asyncio.new_event_loop()
    try:

        async def _run() -> None:
            await _hold(task_id, _Runtime(), _Adapter())

        loop.run_until_complete(_run())
    finally:
        loop.close()
    for watcher in subagent_announce._notice_watchers - before:
        # Left pending on purpose: asyncio need not log that when it is collected.
        watcher._log_destroy_pending = False  # type: ignore[attr-defined]


def test_reset_forgets_a_watcher_whose_event_loop_is_closed() -> None:
    _hold_on_a_loop_that_closes("t-closed-loop")
    # Left behind: the notice, and a watcher that can never run again.
    assert (PARENT, "t-closed-loop") in subagent_announce._held_notices
    (watcher,) = subagent_announce._notice_watchers
    assert not watcher.done() and watcher.get_loop().is_closed()

    reset_held_notices()  # must not raise "Event loop is closed"

    assert subagent_announce._held_notices == {}
    assert subagent_announce._notice_watchers == set()
    reset_held_notices()  # and again, with nothing to forget


async def test_drain_does_not_wait_for_a_watcher_of_another_loop() -> None:
    # Held from a thread with its own, now closed, loop: this loop cannot await it.
    await asyncio.to_thread(_hold_on_a_loop_that_closes, "t-other-loop")
    assert await _is_held("t-other-loop")

    assert await drain_held_notices(timeout=0) is True


def test_a_test_may_leave_a_held_notice_behind() -> None:
    """Leaves one on purpose; the next test checks it is gone."""
    _hold_on_a_loop_that_closes("t-left-behind")
    assert subagent_announce._held_notices


def test_the_next_test_starts_with_no_held_notice() -> None:
    """Whatever ran before in this process, the fixture in ``tests/conftest.py`` cleared it."""
    assert subagent_announce._held_notices == {}
    assert subagent_announce._notice_watchers == set()
