"""``[acp] persistent_idle_s``: an idle persistent harness process is stopped
and the next turn reloads the conversation (``session/load``)."""

from __future__ import annotations

import asyncio
import json
import sys
import time

import pytest
import pytest_asyncio
from acp_runtime_helpers import FAKE_AGENT, make_runtime
from acp_s_fakes import FakeRuntime, Script

from agentos.acp.manager import AcpSessionClosedError, AcpSessionManager
from agentos.gateway.acp_wiring import idle_blocker
from agentos.gateway.config import AcpAgentOverride, AcpConfig
from agentos.session.manager import SessionManager
from agentos.session.storage import SessionStorage

KEY = "agent:main:acp:idle0001"


@pytest_asyncio.fixture
async def sessions():
    store = SessionStorage(":memory:")
    await store.connect()
    mgr = SessionManager(store, inject_time_prefix=False)
    yield mgr
    await store.close()


async def _acp_row(sessions, key: str = KEY, *, mode: str = "persistent", **origin) -> None:
    await sessions.create(
        key,
        agent_id="main",
        origin={"kind": "acp", "agent_id": "claude", "cwd": "/tmp", "mode": mode, **origin},
    )


def _manager(runtime, sessions, **cfg) -> AcpSessionManager:
    return AcpSessionManager(runtime, config=AcpConfig(**cfg), session_manager=sessions)


def _loadable(runtime: FakeRuntime) -> None:
    for handle in runtime.handles:
        handle.agent_capabilities = {"loadSession": True}


def _later(seconds: float) -> float:
    return time.monotonic() + seconds


def test_default_is_thirty_minutes_and_zero_is_allowed() -> None:
    assert AcpConfig().persistent_idle_s == 1800
    assert AcpConfig(persistent_idle_s=0).persistent_idle_s == 0
    with pytest.raises(ValueError):
        AcpConfig(persistent_idle_s=-1)


async def test_idle_persistent_process_stops_and_resumes(sessions) -> None:
    await _acp_row(sessions)
    runtime = FakeRuntime()
    manager = _manager(runtime, sessions, persistent_idle_s=60)
    await manager.run_turn(KEY, "one")
    _loadable(runtime)
    assert await manager.hibernate_idle(now=_later(30)) == []  # not idle long enough
    assert await manager.hibernate_idle(now=_later(61)) == [KEY]
    assert runtime.closed == [("rec-1", False)] and manager.live_count == 0
    origin = (await sessions.get_session(KEY)).origin
    assert origin["idle"] is True and not origin.get("closed")
    status = await manager.status(KEY)
    assert status["idle"] is True and status["closed"] is False and status["live"] is False

    await manager.run_turn(KEY, "two")
    ensures = [c[1] for c in runtime.calls if c[0] == "ensure_session"]
    assert [s.resume_session_id for s in ensures] == [None, "sess-1"]
    assert ensures[1].extra["record_id"] == "rec-1"
    assert (await sessions.get_session(KEY)).origin["idle"] is False
    await manager.shutdown()


async def test_what_keeps_an_idle_process(sessions) -> None:
    await _acp_row(sessions)
    runtime = FakeRuntime()

    # 0 turns it off.
    off = _manager(runtime, sessions, persistent_idle_s=0)
    await off.run_turn(KEY, "one")
    _loadable(runtime)
    assert await off.hibernate_idle(now=_later(10_000)) == []
    await off.shutdown()

    # A harness that cannot reload its conversation keeps its process.
    runtime = FakeRuntime()
    manager = _manager(runtime, sessions, persistent_idle_s=60)
    await manager.run_turn(KEY, "one")
    assert await manager.hibernate_idle(now=_later(61)) == []

    # Something still pending for the session keeps it too.
    _loadable(runtime)
    reasons: list[str | None] = ["approval_pending"]

    async def _blocked(session_key: str) -> str | None:
        assert session_key == KEY
        return reasons[0]

    manager.idle_blocker = _blocked
    assert await manager.hibernate_idle(now=_later(61)) == []
    reasons[0] = None
    assert await manager.hibernate_idle(now=_later(61)) == [KEY]
    await manager.shutdown()


async def test_a_blocker_that_fails_keeps_the_process(sessions) -> None:
    await _acp_row(sessions)
    runtime = FakeRuntime()
    manager = _manager(runtime, sessions, persistent_idle_s=60)
    await manager.run_turn(KEY, "one")
    _loadable(runtime)

    async def _broken(_key: str) -> str | None:
        raise RuntimeError("db gone")

    manager.idle_blocker = _broken
    assert await manager.hibernate_idle(now=_later(61)) == []
    await manager.shutdown()


async def test_running_turn_and_oneshot_are_never_hibernated(sessions) -> None:
    await _acp_row(sessions)
    runtime = FakeRuntime([Script(block=True)])
    manager = _manager(runtime, sessions, persistent_idle_s=60)
    turn = asyncio.create_task(manager.run_turn(KEY, "long"))
    await asyncio.wait_for(runtime.turn_started.wait(), 5)
    _loadable(runtime)
    assert await manager.hibernate_idle(now=_later(10_000)) == []
    runtime.release.set()
    await turn

    oneshot = "agent:main:acp:idle0002"
    await _acp_row(sessions, oneshot, mode="oneshot")
    await manager.run_turn(oneshot, "x")  # closes its own process after the turn
    assert oneshot not in await manager.hibernate_idle(now=_later(10_000))
    await manager.shutdown()


async def test_wiring_blocker_sees_pending_approvals_and_children(sessions) -> None:
    class _Queue:
        def __init__(self) -> None:
            self.pending: list[dict] = []

        def list_pending(self, namespace=None):  # noqa: ANN001
            return list(self.pending)

    queue = _Queue()
    blocker = idle_blocker(session_manager=sessions, approval_queue=queue)
    await _acp_row(sessions)
    assert await blocker(KEY) is None
    queue.pending.append({"params": {"sessionKey": KEY}})
    assert await blocker(KEY) == "approval_pending"
    queue.pending.clear()
    await sessions.create(
        "agent:main:subagent:child1", agent_id="main", spawned_by=KEY, parent_session_key=KEY
    )
    assert await blocker(KEY) == "child_running"


async def test_wiring_blocker_sees_a_delivery_the_outbox_still_owes_it(sessions) -> None:
    """A wake of its children or a reply, written and not handed over yet, keeps the process."""
    from agentos.gateway.subagent_wakes import SubagentWakeOutbox
    from agentos.session_messaging.outbox import Delivery, DurableOutbox
    from agentos.session_messaging.replies import KIND as REPLY_KIND

    await _acp_row(sessions)
    blocker = idle_blocker(session_manager=sessions, approval_queue=None)
    wakes = SubagentWakeOutbox(sessions._storage)
    # Closed, its children still out: that is ``child_running``'s, not a delivery.
    await wakes.await_group(parent_session_key=KEY, parent_task_id="turn-1")
    assert await blocker(KEY) is None

    assert await wakes.claim(
        parent_session_key=KEY,
        parent_task_id="turn-1",
        message="results",
        provenance={"kind": "internal_system"},
        payloads=[],
    )
    assert await blocker(KEY) == "delivery_pending"
    await wakes.delivered(KEY, "turn-1")
    assert await blocker(KEY) is None

    replies = DurableOutbox(sessions._storage, REPLY_KIND)
    await replies.stage(
        Delivery(
            delivery_id="reply-1",
            source_session_key="agent:main:webchat:asked",
            dest_session_key=KEY,
            payload={"text": "the answer"},
        )
    )
    assert await blocker(KEY) == "delivery_pending"
    # Another session's delivery is not this one's.
    assert await blocker("agent:main:acp:other") is None


async def test_wiring_blocker_sees_a_peer_message_waiting_for_its_turn(
    sessions, monkeypatch
) -> None:
    """A message another session sent, queued and not started yet, keeps the process."""
    from agentos.gateway.task_runtime import TaskRuntime
    from agentos.session_messaging import service
    from agentos.tools.builtin import sessions as sessions_tool

    other = "agent:main:webchat:busy"
    gate, busy = asyncio.Event(), asyncio.Event()

    async def _turn(run) -> None:  # noqa: ANN001
        if run.session_key == other:
            busy.set()
            await gate.wait()

    # One slot, held by another session: the peer's message waits in the queue.
    runtime = TaskRuntime(
        storage=sessions._storage,
        turn_handler=_turn,
        max_concurrency=1,
        running_heartbeat_interval_s=None,
    )
    monkeypatch.setattr(sessions_tool, "_task_runtime", runtime)
    try:
        await _acp_row(sessions)
        await sessions.create(other, agent_id="main")
        blocker = idle_blocker(session_manager=sessions, approval_queue=None)
        assert await blocker(KEY) is None
        await service.send(
            sessions=sessions, runtime=runtime, session_key=other, message="x", authority=None
        )
        await asyncio.wait_for(busy.wait(), 5)
        sent = await service.send(
            sessions=sessions,
            runtime=runtime,
            session_key=KEY,
            message="a question from a peer",
            authority=None,
            sender=service.Sender(session_key=other, agent_id="main"),
        )
        assert sent.task_id is not None
        assert [str(t.status) for t in await runtime.list(session_key=KEY)] == ["queued"]
        assert await blocker(KEY) == "turn_queued"

        gate.set()
        await runtime.wait(sent.task_id, timeout=5)
        assert await blocker(KEY) is None
    finally:
        await runtime.shutdown()


async def test_two_turns_arriving_together_for_a_hibernated_session_reload_it_once(
    sessions,
) -> None:
    """Two turns arriving together for a stopped process: one reload, one process."""
    await _acp_row(sessions)
    runtime = FakeRuntime()
    manager = _manager(runtime, sessions, persistent_idle_s=60)
    await manager.run_turn(KEY, "one")
    _loadable(runtime)
    assert await manager.hibernate_idle(now=_later(61)) == [KEY]

    await asyncio.gather(manager.run_turn(KEY, "from peer a"), manager.run_turn(KEY, "from peer b"))
    ensures = [c[1] for c in runtime.calls if c[0] == "ensure_session"]
    assert [s.resume_session_id for s in ensures] == [None, "sess-1"]
    assert manager.live_count == 1
    await manager.shutdown()


async def test_peer_messages_to_a_hibernated_session_reload_it_once(tmp_path) -> None:
    """Two messages another session sends together, through sessions_send and the
    task runtime, to a harness whose process was stopped: one reload, one process."""
    from acp_s_harness import acp_rig

    from agentos.tools.builtin import sessions as sessions_tool

    async with acp_rig(tmp_path, persistent_idle_s=60) as rig:
        out = json.loads(
            await sessions_tool.sessions_spawn(
                runtime="acp", acp_agent="claude", task="one", mode="persistent"
            )
        )
        key = out["session_key"]
        await rig.task_runtime.wait(out["task_id"], timeout=5)
        _loadable(rig.runtime)
        assert await rig.manager.hibernate_idle(now=_later(61)) == [key]

        sent = await asyncio.gather(
            *(
                sessions_tool.sessions_send(key, text, wait_seconds=0, expect_reply=False)
                for text in ("from peer a", "from peer b")
            )
        )
        for result in sent:
            await rig.task_runtime.wait(json.loads(result)["task_id"], timeout=5)

        ensures = [c[1] for c in rig.runtime.calls if c[0] == "ensure_session"]
        assert [s.resume_session_id for s in ensures] == [None, "sess-1"]
        prompts = [c[1] for c in rig.runtime.calls if c[0] == "start_turn"]
        assert any("from peer a" in p for p in prompts) and any("from peer b" in p for p in prompts)
        assert rig.manager.live_count == 1


async def test_real_harness_reloads_its_conversation_after_hibernation(sessions, tmp_path) -> None:
    """Through the real runtime and a real harness process (the fake ACP agent):
    the process is stopped and the next turn comes back with ``session/load``."""
    config = AcpConfig(
        persistent_idle_s=60,
        agents={
            "fake": AcpAgentOverride(
                command=sys.executable,
                args=[FAKE_AGENT],
                env={"FAKE_ACP_SCRIPT": "load_session_ok"},
            )
        },
    )
    runtime = make_runtime(tmp_path, config)
    await sessions.create(
        KEY,
        agent_id="main",
        origin={"kind": "acp", "agent_id": "fake", "cwd": str(tmp_path), "mode": "persistent"},
    )
    manager = AcpSessionManager(runtime, config=config, session_manager=sessions)
    try:
        first = await manager.run_turn(KEY, "one")
        assert "one" in first.text
        pid = manager.list_sessions()[0]["pid"]
        assert pid and manager.live_count == 1

        assert await manager.hibernate_idle(now=_later(61)) == [KEY]
        assert manager.live_count == 0 and runtime.live_handles() == []
        session_id = (await sessions.get_session(KEY)).origin["acp_session_id"]

        second = await manager.run_turn(KEY, "two")
        assert second.text.startswith(f"resumed:{session_id}: ")
        assert manager.list_sessions()[0]["pid"] != pid
    finally:
        await manager.shutdown()
        await runtime.aclose()


async def test_sweep_timer_is_armed_after_a_turn_and_cancelled_at_shutdown(sessions) -> None:
    await _acp_row(sessions)
    manager = _manager(FakeRuntime(), sessions, persistent_idle_s=60)
    await manager.run_turn(KEY, "one")
    timer = manager._idle_timer
    assert timer is not None and not timer.cancelled()
    await manager.shutdown()
    assert timer.cancelled() and manager._idle_timer is None

    off = _manager(FakeRuntime(), sessions, persistent_idle_s=0)
    await off.run_turn(KEY, "one")
    assert off._idle_timer is None
    await off.shutdown()


async def test_a_turn_arriving_while_the_process_closes_waits_and_reloads(sessions) -> None:
    """A turn that arrives while hibernation is stopping the process waits for the
    close (the session lock), then starts the harness again and reloads the
    conversation; it never runs on the handle being closed."""
    await _acp_row(sessions)
    runtime = FakeRuntime()
    manager = _manager(runtime, sessions, persistent_idle_s=60)
    await manager.run_turn(KEY, "one")
    _loadable(runtime)

    closing, finish_close = asyncio.Event(), asyncio.Event()
    real_close = runtime.close

    async def _slow_close(handle, *, discard: bool = False) -> None:
        closing.set()
        await finish_close.wait()
        await real_close(handle, discard=discard)

    runtime.close = _slow_close  # type: ignore[method-assign]
    sweep = asyncio.create_task(manager.hibernate_idle(now=_later(61)))
    await asyncio.wait_for(closing.wait(), 5)
    turn = asyncio.create_task(manager.run_turn(KEY, "two"))
    await asyncio.sleep(0.05)
    # The turn is held until the old process is gone.
    assert not turn.done()
    assert [c[0] for c in runtime.calls].count("ensure_session") == 1

    finish_close.set()
    assert await asyncio.wait_for(sweep, 5) == [KEY]
    await asyncio.wait_for(turn, 5)
    assert runtime.closed == [("rec-1", False)]
    ensures = [c[1] for c in runtime.calls if c[0] == "ensure_session"]
    assert [s.resume_session_id for s in ensures] == [None, "sess-1"]
    assert manager.live_count == 1
    assert (await sessions.get_session(KEY)).origin["idle"] is False
    await manager.shutdown()


async def test_the_cascade_closes_a_hibernated_session_and_it_is_not_reloaded(sessions) -> None:
    """A session stopped while idle is still a harness child: ending its parent closes it."""
    parent = "agent:main:webchat:idleroot"
    await sessions.create(parent, agent_id="main")
    await sessions.create(
        KEY,
        agent_id="main",
        spawned_by=parent,
        origin={"kind": "acp", "agent_id": "claude", "cwd": "/tmp", "mode": "persistent"},
    )
    runtime = FakeRuntime()
    manager = _manager(runtime, sessions, persistent_idle_s=60)
    sessions.attach_harness_closer(lambda key, reason: manager.close(key, reason=reason))
    await manager.run_turn(KEY, "one")
    _loadable(runtime)
    assert await manager.hibernate_idle(now=_later(61)) == [KEY]

    await sessions.kill_session(parent)

    row = await sessions.get_session(KEY)
    assert str(row.lifecycle) == "closed"
    assert row.origin["closed"] is True and row.origin["idle"] is False
    assert row.origin["closed_reason"] == "parent_session_kill"
    with pytest.raises(AcpSessionClosedError):
        await manager.run_turn(KEY, "two")
    assert [c[0] for c in runtime.calls].count("ensure_session") == 1
    # A closed session is never a hibernation candidate again.
    assert await manager.hibernate_idle(now=_later(10_000)) == []
    await manager.shutdown()


async def test_a_suspended_session_is_not_pruned_hibernated_or_reloaded(
    sessions, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A retry suspended it: the flag outlives the idle-state prune, and nothing reloads it."""
    from agentos.acp import manager as manager_mod

    await _acp_row(sessions)
    runtime = FakeRuntime()
    manager = _manager(runtime, sessions, persistent_idle_s=60)
    await manager.run_turn(KEY, "one")
    _loadable(runtime)
    await manager.suspend(KEY, reason="superseded_by_retry")
    ensures = [c[0] for c in runtime.calls].count("ensure_session")

    # Every process-less state over the bound is pruned, except a suspended one.
    monkeypatch.setattr(manager_mod, "_MAX_IDLE_STATES", 0)
    manager._prune_idle_states()
    assert await manager.hibernate_idle(now=_later(10_000)) == []
    with pytest.raises(AcpSessionClosedError):
        await manager.run_turn(KEY, "two")
    with pytest.raises(AcpSessionClosedError):
        await manager.set_mode(KEY, "plan")
    assert [c[0] for c in runtime.calls].count("ensure_session") == ensures

    manager.resume(KEY)
    await manager.run_turn(KEY, "three")
    assert [c[0] for c in runtime.calls].count("ensure_session") == ensures + 1
    await manager.shutdown()
