"""Ending a session ends everything under it, at any depth.

* Killing a session closes the sessions it spawned whose run already ended,
  and theirs: none goes on taking messages under a parent that is gone.
* A turn that a later message started on a descendant is stopped with it,
  even when the session in between is idle. Stopping (not killing) the root
  finds it too.
* A coding-harness session is not closed by a killed turn; closing the
  harness closes it.
* Compaction writes a session row back without reopening it.
* A reported subagent's row left ``running`` by an older gateway is ended.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest

from agentos.acp.manager import AcpSessionManager
from agentos.gateway import run_abort
from agentos.session.manager import SessionManager
from agentos.session.models import AgentTaskStatus, SessionLifecycle, SessionStatus
from agentos.session.storage import CHILD_REPORT_KEY, SessionStorage

ROOT = "agent:main:webchat:root"
CHILD = "agent:main:subagent:child"
GRANDCHILD = "agent:main:subagent:grandchild"
HARNESS = "agent:claude:acp:run1"


class _Runtime:
    """A task runtime that only knows which sessions have a turn."""

    def __init__(self, busy: set[str] | None = None) -> None:
        self.busy = set(busy or ())
        self.cancelled: list[tuple[str, str]] = []

    def sessions_with_unfinished_work(self) -> list[str]:
        return sorted(self.busy)

    def has_unfinished_work(self, session_key: str) -> bool:
        return session_key in self.busy

    def active_task_ids(self, session_key: str) -> list[str]:
        return [f"task-{session_key}"] if session_key in self.busy else []

    def active_child_session_keys(self, session_key: str) -> list[str]:
        return []

    async def cancel(self, *, session_key: str, source: str, reason: str) -> list[str]:
        self.cancelled.append((session_key, source))
        self.busy.discard(session_key)
        return []


@pytest.fixture
async def storage() -> AsyncIterator[SessionStorage]:
    store = SessionStorage(":memory:")
    await store.connect()
    yield store
    await store.close()


@pytest.fixture
def runtime() -> _Runtime:
    return _Runtime()


@pytest.fixture
def manager(storage: SessionStorage, runtime: _Runtime) -> SessionManager:
    mgr = SessionManager(storage, inject_time_prefix=False)
    mgr.attach_task_runtime(runtime)
    return mgr


async def _family(
    manager: SessionManager, *, child: str = "done", grandchild: str = "done"
) -> None:
    """ROOT spawned CHILD, which spawned GRANDCHILD; both in the given status."""
    await manager.create(ROOT)
    await manager.create(CHILD, spawned_by=ROOT)
    await manager.create(GRANDCHILD, spawned_by=CHILD)
    for key, status in ((CHILD, child), (GRANDCHILD, grandchild)):
        if status != "running":
            await manager.finish(key, status=status)


async def _state(manager: SessionManager, key: str) -> tuple[str, str]:
    node = await manager.get_session(key)
    assert node is not None
    return str(node.status), str(node.lifecycle)


async def test_killing_a_session_closes_the_children_whose_run_ended(
    manager: SessionManager,
) -> None:
    await _family(manager)

    await manager.kill_session(ROOT)

    assert await _state(manager, ROOT) == ("killed", "closed")
    # How their runs ended stays on the rows.
    assert await _state(manager, CHILD) == ("done", "closed")
    assert await _state(manager, GRANDCHILD) == ("done", "closed")


async def test_killing_a_session_stops_a_later_turn_on_a_grandchild_under_an_idle_child(
    manager: SessionManager, runtime: _Runtime
) -> None:
    await _family(manager)
    runtime.busy = {GRANDCHILD}  # a message sent to it after it reported

    await manager.kill_session(ROOT)

    assert (GRANDCHILD, "parent_session_kill") in runtime.cancelled
    assert await _state(manager, GRANDCHILD) == ("done", "closed")


async def test_killing_a_session_kills_a_grandchild_still_running_under_an_ended_child(
    manager: SessionManager, runtime: _Runtime
) -> None:
    await _family(manager, grandchild="running")
    runtime.busy = {GRANDCHILD}

    await manager.kill_session(ROOT)

    assert await _state(manager, CHILD) == ("done", "closed")
    assert await _state(manager, GRANDCHILD) == ("killed", "closed")


async def test_a_session_that_opts_out_of_the_cascade_keeps_its_children_open(
    manager: SessionManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _family(manager)

    async def _no_cascade(node: Any) -> bool:
        return False

    monkeypatch.setattr(manager, "_cascade_on_kill", _no_cascade)
    await manager.kill_session(ROOT)

    assert await _state(manager, ROOT) == ("killed", "closed")
    assert await _state(manager, CHILD) == ("done", "open")


async def test_closing_a_session_whose_run_ended_keeps_its_record_and_reaches_its_children(
    manager: SessionManager, runtime: _Runtime
) -> None:
    await _family(manager)
    before = await manager.get_session(CHILD)
    assert before is not None
    runtime.busy = {CHILD, GRANDCHILD}

    closed = await manager.close_session(CHILD)

    assert closed.lifecycle == SessionLifecycle.CLOSED
    after = await manager.get_session(CHILD)
    assert after is not None
    assert (after.status, after.ended_at, after.runtime_ms) == (
        before.status,
        before.ended_at,
        before.runtime_ms,
    )
    assert {key for key, _source in runtime.cancelled} == {CHILD, GRANDCHILD}
    assert await _state(manager, GRANDCHILD) == ("done", "closed")
    assert await _state(manager, ROOT) == ("running", "open")
    with pytest.raises(KeyError):
        await manager.close_session("agent:main:subagent:nope")


async def test_the_end_and_the_closing_of_a_killed_session_are_one_write(
    manager: SessionManager, storage: SessionStorage, monkeypatch: pytest.MonkeyPatch
) -> None:
    await manager.create(ROOT)
    await manager.create(CHILD, spawned_by=ROOT)

    async def _never(session_key: str, lifecycle: str) -> bool:
        raise AssertionError("the lifecycle is written with the end, not after it")

    monkeypatch.setattr(storage, "set_session_lifecycle", _never)
    await manager.kill_session(CHILD)

    assert await _state(manager, CHILD) == ("killed", "closed")


# ── stopping (not killing) the root ──────────────────────────────────────────


async def test_stopping_a_session_finds_a_busy_grandchild_under_an_idle_child(
    manager: SessionManager, runtime: _Runtime, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(run_abort, "_acp_manager", lambda: None)
    await _family(manager)
    runtime.busy = {GRANDCHILD, "agent:main:webchat:someone-else"}

    live = await run_abort.find_live_descendants(runtime, manager, ROOT)

    assert live == [GRANDCHILD]
    assert await run_abort.find_live_descendants(runtime, manager, CHILD) == [GRANDCHILD]
    assert await run_abort.find_live_descendants(runtime, manager, GRANDCHILD) == []


# ── coding-harness sessions ──────────────────────────────────────────────────


async def test_a_killed_harness_turn_leaves_the_session_open(manager: SessionManager) -> None:
    await manager.create(ROOT)
    await manager.create(HARNESS, spawned_by=ROOT, origin={"kind": "acp"})

    await manager.kill_session(HARNESS)

    # ``send_to_acp_session`` resumes a killed harness session.
    assert await _state(manager, HARNESS) == ("killed", "open")


async def test_the_cascade_closes_a_harness_session_through_the_harness(
    manager: SessionManager,
) -> None:
    """Under a parent that is gone a harness would otherwise be resumed by any message."""
    await manager.create(ROOT)
    await manager.create(HARNESS, spawned_by=ROOT, origin={"kind": "acp", "mode": "session"})
    acp = AcpSessionManager(None, session_manager=manager)
    manager.attach_harness_closer(lambda key, reason: acp.close(key, reason=reason))

    await manager.kill_session(ROOT)

    node = await manager.get_session(HARNESS)
    assert node is not None
    assert (str(node.status), str(node.lifecycle)) == ("killed", "closed")
    assert node.origin["closed"] is True
    assert node.origin["closed_reason"] == "parent_session_kill"


async def test_the_cascade_closes_a_harness_whose_turn_already_ended(
    manager: SessionManager,
) -> None:
    await manager.create(ROOT)
    await manager.create(HARNESS, spawned_by=ROOT, origin={"kind": "acp", "mode": "session"})
    await manager.finish(HARNESS, status=SessionStatus.DONE)
    closed: list[tuple[str, str]] = []

    async def closer(key: str, reason: str) -> None:
        closed.append((key, reason))
        await manager.set_lifecycle(key, "closed")

    manager.attach_harness_closer(closer)

    await manager.close_session(ROOT)

    assert closed == [(HARNESS, "parent_session_kill")]
    assert await _state(manager, HARNESS) == ("done", "closed")


async def test_without_a_harness_runtime_the_cascade_still_closes_the_row(
    manager: SessionManager,
) -> None:
    await manager.create(ROOT)
    await manager.create(HARNESS, spawned_by=ROOT, origin={"kind": "acp"})

    await manager.kill_session(ROOT)

    assert await _state(manager, HARNESS) == ("killed", "closed")


async def test_a_harness_closer_that_fails_does_not_leave_the_session_open(
    manager: SessionManager,
) -> None:
    await manager.create(ROOT)
    await manager.create(HARNESS, spawned_by=ROOT, origin={"kind": "acp"})

    async def closer(_key: str, _reason: str) -> None:
        raise RuntimeError("harness runtime down")

    manager.attach_harness_closer(closer)

    await manager.kill_session(ROOT)

    assert await _state(manager, HARNESS) == ("killed", "closed")


async def test_a_child_closed_on_its_own_does_not_hide_its_running_children(
    manager: SessionManager, runtime: _Runtime
) -> None:
    """CHILD was closed without a cascade; killing ROOT later still reaches GRANDCHILD."""
    await _family(manager, child="done", grandchild="running")
    await manager.set_lifecycle(CHILD, "closed")
    runtime.busy = {GRANDCHILD}

    await manager.kill_session(ROOT)

    assert await _state(manager, CHILD) == ("done", "closed")
    assert await _state(manager, GRANDCHILD) == ("killed", "closed")
    assert (GRANDCHILD, "agent_tool_kill") in runtime.cancelled or any(
        key == GRANDCHILD for key, _ in runtime.cancelled
    )


async def test_closing_the_harness_closes_the_session(manager: SessionManager) -> None:
    await manager.create(ROOT)
    await manager.create(HARNESS, spawned_by=ROOT, origin={"kind": "acp", "mode": "session"})
    await manager.finish(HARNESS, status=SessionStatus.KILLED)
    acp = AcpSessionManager(None, session_manager=manager)

    await acp.close(HARNESS, reason="acp_tool_close")

    node = await manager.get_session(HARNESS)
    assert node is not None
    assert node.lifecycle == SessionLifecycle.CLOSED
    assert node.origin["closed"] is True and node.origin["closed_reason"] == "acp_tool_close"


# ── compaction ───────────────────────────────────────────────────────────────


async def test_a_compaction_rewrite_does_not_reopen_or_unpin_a_session(
    storage: SessionStorage, manager: SessionManager
) -> None:
    await manager.create(ROOT)
    snapshot = await storage.get_session(ROOT)  # what the compaction read
    assert snapshot is not None
    await storage.set_session_lifecycle(ROOT, SessionLifecycle.CLOSED)
    await storage.set_session_pinned_at(ROOT, 1234)

    snapshot.total_tokens = 99
    await storage.rewrite_compacted_session(node=snapshot, summary=None, entries=[])

    node = await storage.get_session(ROOT)
    assert node is not None
    assert node.total_tokens == 99
    assert node.lifecycle == SessionLifecycle.CLOSED
    assert node.pinned_at == 1234


# ── rows an older gateway left running ───────────────────────────────────────


async def _reported_child(
    storage: SessionStorage,
    manager: SessionManager,
    key: str,
    *,
    task_status: str = AgentTaskStatus.SUCCEEDED,
    reported: bool = True,
) -> None:
    await manager.create(key, spawned_by=ROOT)
    details = {CHILD_REPORT_KEY: {"status": "succeeded"}} if reported else {}
    await storage.conn.execute(
        "INSERT INTO agent_tasks (task_id, session_key, agent_id, source_kind, queue_mode, "
        "status, details, created_at, updated_at) "
        "VALUES (?, ?, 'main', 'subagent', 'followup', ?, ?, 1, 1)",
        (f"task-{key}", key, str(task_status), json.dumps(details)),
    )
    await storage.conn.commit()


async def test_a_reported_subagent_left_running_is_ended(
    storage: SessionStorage, manager: SessionManager
) -> None:
    await manager.create(ROOT)
    stuck = "agent:main:subagent:stuck"
    working = "agent:main:subagent:working"
    mid_turn = "agent:main:subagent:mid-turn"
    await _reported_child(storage, manager, stuck)
    await _reported_child(storage, manager, working, reported=False)
    await _reported_child(storage, manager, mid_turn, task_status=AgentTaskStatus.RUNNING)
    await manager.create(HARNESS, spawned_by=ROOT, origin={"kind": "acp"})

    assert await storage.finish_reported_running_children() == 1

    node = await storage.get_session(stuck)
    assert node is not None
    assert (node.status, node.lifecycle) == ("done", "open")
    assert node.ended_at is not None
    for key in (ROOT, working, mid_turn, HARNESS):
        assert (await _state(manager, key))[0] == "running", key
    assert await storage.finish_reported_running_children() == 0

async def test_a_harness_whose_closer_failed_is_not_reopened_by_a_message(
    manager: SessionManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row is closed but ``origin.closed`` was never written (the harness
    runtime was down): ``sessions_send`` must not resume it, now or after a restart."""
    from agentos.tools.builtin import acp_spawn
    from agentos.tools.builtin import sessions as sessions_tool
    from agentos.tools.types import SafeToolError

    await manager.create(ROOT)
    await manager.create(HARNESS, spawned_by=ROOT, origin={"kind": "acp"})

    async def closer(_key: str, _reason: str) -> None:
        raise RuntimeError("harness runtime down")

    manager.attach_harness_closer(closer)
    await manager.kill_session(ROOT)
    node = await manager.get_session(HARNESS)
    assert node is not None and not node.origin.get("closed")
    monkeypatch.setattr(sessions_tool, "_session_manager", manager)

    with pytest.raises(SafeToolError, match="is closed"):
        await acp_spawn.send_to_acp_session(HARNESS, "carry on")

