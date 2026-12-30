"""Attempt fencing and ``sessions_spawn(retry_of=...)`` for child runs.

The rig drives the real ``TaskRuntime``, session store and completion
announce; only the model's part is scripted. What must hold:

* a retry starts the next attempt in a new child session, and the replaced
  attempt's completion -- its stop, or a late success -- never reaches the
  parent; the retry's completion does, with ``attempt`` and ``outcome``;
* only the session that spawned a child may retry it, only from the same
  requester, only its latest attempt, and at most ``[subagents] max_retries``
  times;
* completions carry ``outcome`` (succeeded / failed), and one written before
  the field existed derives it from its status.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest

from agentos.gateway import run_abort, subagent_announce
from agentos.gateway.boot import _make_task_session_lifecycle_listener
from agentos.gateway.config import GatewayConfig, SubagentsGatewayConfig
from agentos.gateway.routing import RouteEnvelope, SourceKind, tool_context_from_envelope
from agentos.gateway.subagent_announce import _format_parent_wake_message
from agentos.gateway.task_runtime import SubagentCompletionEvent, TaskRuntime
from agentos.session import attempts
from agentos.session.manager import SessionManager
from agentos.session.models import AgentTaskStatus
from agentos.session.storage import SessionStorage
from agentos.session_messaging.errors import SessionNotOpenError
from agentos.tools.builtin import sessions as sessions_tool
from agentos.tools.types import ToolError, TurnRequester, current_tool_context

MAIN = "agent:main:webchat:attempts"
OTHER = "agent:main:webchat:someone-else"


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
    """The model's part: each child answers when its gate opens."""

    def __init__(self, manager: SessionManager) -> None:
        self.manager = manager
        self.gates: dict[str, asyncio.Event] = {}
        self.started: list[str] = []

    def gate(self, key: str) -> asyncio.Event:
        return self.gates.setdefault(key, asyncio.Event())

    async def __call__(self, run: Any) -> None:
        if run.session_key == MAIN or run.session_key == OTHER:
            await self.manager.append_message(run.session_key, role="assistant", content="ok")
            return
        self.started.append(run.session_key)
        await self.gate(run.session_key).wait()
        await self.manager.append_message(
            run.session_key, role="assistant", content=f"DONE {run.session_key}"
        )


class _Rig:
    def __init__(self, storage: SessionStorage, monkeypatch: pytest.MonkeyPatch) -> None:
        self.manager = SessionManager(storage)
        self.workers = _Workers(self.manager)
        self.reported: list[SubagentCompletionEvent] = []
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
        self.config = GatewayConfig()
        monkeypatch.setattr(sessions_tool, "_session_manager", self.manager)
        monkeypatch.setattr(sessions_tool, "_task_runtime", self.runtime)
        monkeypatch.setattr(sessions_tool, "_gateway_config", self.config)
        subagent_announce.set_background_completion_manager(None)

    async def _announce(self, event: SubagentCompletionEvent) -> None:
        try:
            # No runtime: the parent's wake turn is not what these tests are about.
            await subagent_announce.announce_subagent_completion(
                event, session_manager=self.manager, task_runtime=None
            )
        finally:
            # Once the announce is over: what it wrote is there to read.
            self.reported.append(event)

    async def call(
        self, tool: Any, *, session_key: str = MAIN, requester: str | None = None, **kwargs: Any
    ) -> Any:
        await self.manager.get_or_create(session_key)
        ctx = tool_context_from_envelope(
            RouteEnvelope(
                source_kind=SourceKind.SYSTEM,
                source_name="test",
                agent_id="main",
                session_key=session_key,
            )
        )
        ctx.task_id = f"turn-{session_key}"
        if requester is not None:
            ctx.requester = TurnRequester(sender_id=requester)
        token = current_tool_context.set(ctx)
        try:
            return json.loads(await tool(**kwargs))
        finally:
            current_tool_context.reset(token)

    async def spawn(self, **kwargs: Any) -> dict[str, Any]:
        return await self.call(sessions_tool.sessions_spawn, **kwargs)

    async def completions(self, parent: str = MAIN) -> list[dict[str, Any]]:
        entries = await self.manager.read_transcript(parent, limit=100)
        out: list[dict[str, Any]] = []
        for entry in entries:
            content = entry.get("content") or ""
            if entry.get("role") == "system" and "subagent_completion" in content:
                out.append(json.loads(content))
        return out

    async def close(self) -> None:
        await self.runtime.shutdown()


@pytest.fixture
async def rig(storage: SessionStorage, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[_Rig]:
    the_rig = _Rig(storage, monkeypatch)
    yield the_rig
    await the_rig.close()


async def test_a_retry_replaces_the_running_attempt_and_only_the_retry_reports(rig: _Rig) -> None:
    first = await rig.spawn(task="write the report")
    first_key = first["session_key"]
    await _until(lambda: first_key in rig.workers.started, "the first attempt to start")

    retried = await rig.spawn(retry_of=first_key)
    second_key = retried["session_key"]

    assert second_key != first_key
    assert retried["attempt"] == 2 and retried["retry_of"] == first_key
    # The replaced attempt is stopped; its end is fenced, not reported.
    await _until(lambda: any(e.child_session_key == first_key for e in rig.reported), "A's end")
    assert await rig.completions() == []
    first_row = await rig.manager.get_session(first_key)
    record = attempts.attempt_of(first_row.origin)
    assert record is not None and record["superseded_by_session"] == second_key
    assert str(first_row.status) != "running"

    rig.workers.gate(second_key).set()
    await _until(lambda: any(e.child_session_key == second_key for e in rig.reported), "B's end")
    reports = await rig.completions()
    assert [r["child_session_key"] for r in reports] == [second_key]
    assert reports[0]["outcome"] == "succeeded"
    assert reports[0]["attempt"] == 2 and reports[0]["retry_of"] == first_key
    second_row = await rig.manager.get_session(second_key)
    assert second_row.origin["task"] == "write the report"  # task defaults to the previous one


async def test_a_late_success_of_the_replaced_attempt_is_ignored(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A run the retry could not stop (it ends on its own, later).
    async def _cannot_stop(*_args: Any, **_kwargs: Any) -> list[str]:
        return []

    monkeypatch.setattr(run_abort, "stop_child_sessions", _cannot_stop)
    first_key = (await rig.spawn(task="audit"))["session_key"]
    await _until(lambda: first_key in rig.workers.started, "the first attempt to start")
    second_key = (await rig.spawn(retry_of=first_key))["session_key"]

    rig.workers.gate(second_key).set()
    await _until(lambda: any(e.child_session_key == second_key for e in rig.reported), "B's end")
    rig.workers.gate(first_key).set()
    await _until(lambda: any(e.child_session_key == first_key for e in rig.reported), "A's end")
    late = next(e for e in rig.reported if e.child_session_key == first_key)

    assert late.status == AgentTaskStatus.SUCCEEDED and late.attempt_id
    assert [r["child_session_key"] for r in await rig.completions()] == [second_key]


async def test_a_child_without_retry_reports_as_before_with_an_outcome(rig: _Rig) -> None:
    key = (await rig.spawn(task="one shot"))["session_key"]
    rig.workers.gate(key).set()
    await _until(lambda: bool(rig.reported), "the child's end")

    (report,) = await rig.completions()
    assert report["status"] == "succeeded" and report["outcome"] == "succeeded"
    assert report["attempt"] == 1 and "retry_of" not in report


async def test_only_the_spawning_session_may_retry_a_child(rig: _Rig) -> None:
    key = (await rig.spawn(task="private work"))["session_key"]

    with pytest.raises(ToolError, match="RETRY_REFUSED: .*not spawned by this session"):
        await rig.call(sessions_tool.sessions_spawn, session_key=OTHER, retry_of=key)
    row = await rig.manager.get_session(key)
    assert not attempts.stale_attempt(row.origin, None)


async def test_a_retried_peer_stays_in_its_group_and_a_sibling_may_not_retry_it(
    rig: _Rig,
) -> None:
    from agentos.session_messaging.policy import peer_group_of

    first_key = (await rig.spawn(task="t", peers=True))["session_key"]
    sibling_key = (await rig.spawn(task="u", peers=True))["session_key"]
    group = peer_group_of(await rig.manager.get_session(first_key))
    assert group == MAIN

    # A peer is not the session that spawned its sibling.
    with pytest.raises(ToolError, match="RETRY_REFUSED: .*not spawned by this session"):
        await rig.call(sessions_tool.sessions_spawn, session_key=sibling_key, retry_of=first_key)
    assert not attempts.stale_attempt((await rig.manager.get_session(first_key)).origin, None)

    # The parent's retry, without peers=true, keeps the group.
    second_key = (await rig.spawn(retry_of=first_key))["session_key"]
    assert peer_group_of(await rig.manager.get_session(second_key)) == group


async def test_another_requester_in_the_same_chat_may_not_retry(rig: _Rig) -> None:
    key = (await rig.call(sessions_tool.sessions_spawn, requester="alice", task="t"))["session_key"]

    with pytest.raises(ToolError, match="RETRY_REFUSED: .*another person"):
        await rig.call(sessions_tool.sessions_spawn, requester="mallory", retry_of=key)
    # The same person, or the agent's own follow-up turn, may.
    again = await rig.call(sessions_tool.sessions_spawn, requester="alice", retry_of=key)
    assert again["attempt"] == 2


async def test_only_the_latest_attempt_may_be_retried(rig: _Rig) -> None:
    first_key = (await rig.spawn(task="t"))["session_key"]
    second_key = (await rig.spawn(retry_of=first_key))["session_key"]

    with pytest.raises(ToolError, match=f"already retried; retry the latest attempt, {second_key}"):
        await rig.spawn(retry_of=first_key)


async def test_a_retry_keeps_the_agent_and_the_harness(rig: _Rig) -> None:
    key = (await rig.spawn(task="t"))["session_key"]

    with pytest.raises(ToolError, match="RETRY_REFUSED: .*agent_id='main'; a retry keeps it"):
        await rig.spawn(retry_of=key, agent_id="other")
    with pytest.raises(ToolError, match="RETRY_REFUSED: .*acp_agent=None; a retry keeps it"):
        await rig.spawn(retry_of=key, acp_agent="claude")
    row = await rig.manager.get_session(key)
    assert not attempts.stale_attempt(row.origin, None)
    # Naming the same agent is fine.
    assert (await rig.spawn(retry_of=key, agent_id="main"))["attempt"] == 2


async def test_retries_stop_at_the_configured_cap(rig: _Rig) -> None:
    rig.config.subagents = SubagentsGatewayConfig(max_retries=2)
    key = (await rig.spawn(task="flaky"))["session_key"]
    for expected in (2, 3):
        result = await rig.spawn(retry_of=key)
        assert result["attempt"] == expected
        key = result["session_key"]

    with pytest.raises(ToolError, match="RETRY_LIMIT_REACHED: .*attempt 3.*max_retries \\(2\\)"):
        await rig.spawn(retry_of=key)
    # The refused retry left the latest attempt current.
    row = await rig.manager.get_session(key)
    assert not attempts.stale_attempt(row.origin, None)


async def test_a_retry_whose_spawn_fails_leaves_the_previous_attempt_current(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = (await rig.spawn(task="t"))["session_key"]

    async def _broken(*_args: Any, **_kwargs: Any) -> Any:
        raise ToolError("enqueue refused")

    enqueue = rig.runtime.enqueue
    monkeypatch.setattr(rig.runtime, "enqueue", _broken)
    with pytest.raises(ToolError, match="enqueue refused"):
        await rig.spawn(retry_of=key)
    row = await rig.manager.get_session(key)
    assert not attempts.stale_attempt(row.origin, None)
    assert await rig.manager.is_open(key)
    # The row the failed spawn left does not count as its retry.
    monkeypatch.setattr(rig.runtime, "enqueue", enqueue)
    assert (await rig.spawn(retry_of=key))["attempt"] == 2


async def test_a_retry_that_fails_after_its_child_started_leaves_one_live_attempt(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    first_key = (await rig.spawn(task="t"))["session_key"]
    await _until(lambda: first_key in rig.workers.started, "the first attempt to start")

    enqueue = rig.runtime.enqueue

    async def _started_then_broken(*args: Any, **kwargs: Any) -> Any:
        await enqueue(*args, **kwargs)
        raise ToolError("failed after the child started")

    monkeypatch.setattr(rig.runtime, "enqueue", _started_then_broken)
    with pytest.raises(ToolError, match="failed after the child started"):
        await rig.spawn(retry_of=first_key)
    monkeypatch.setattr(rig.runtime, "enqueue", enqueue)
    (left_key,) = [k for k in rig.workers.started if k != first_key] or [None]
    assert left_key is not None

    # The child the failed retry started is fenced and stopped; the first is current.
    left = (await rig.manager.get_session(left_key)).origin
    assert attempts.stale_attempt(left, None)
    # ...and closed: no message starts it again next to the first.
    assert not await rig.manager.is_open(left_key)
    with pytest.raises(SessionNotOpenError):
        await _message(rig, left_key)
    assert not attempts.stale_attempt((await rig.manager.get_session(first_key)).origin, None)
    assert await rig.manager.is_open(first_key)
    await _until(lambda: any(e.child_session_key == left_key for e in rig.reported), "its end")
    rig.workers.gate(left_key).set()
    rig.workers.gate(first_key).set()
    await _until(lambda: any(e.child_session_key == first_key for e in rig.reported), "A's end")
    assert [r["child_session_key"] for r in await rig.completions()] == [first_key]


async def _settled() -> None:
    from agentos.tools.builtin import spawn_retry

    while getattr(spawn_retry, "_deliveries", None):
        await asyncio.gather(*spawn_retry._deliveries)


async def test_an_attempt_that_ends_while_its_failing_retry_starts_still_reports(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    first_key = (await rig.spawn(task="t"))["session_key"]
    await _until(lambda: first_key in rig.workers.started, "A to start")

    async def _a_ends_then_broken(*_args: Any, **_kwargs: Any) -> Any:
        # A finishes while the retry's harness is still starting; then the spawn fails.
        rig.workers.gate(first_key).set()
        await _until(lambda: any(e.child_session_key == first_key for e in rig.reported), "A")
        assert await rig.completions() == []  # held, not dropped
        raise ToolError("harness unavailable")

    monkeypatch.setattr(rig.runtime, "enqueue", _a_ends_then_broken)
    with pytest.raises(ToolError, match="harness unavailable"):
        await rig.spawn(retry_of=first_key)

    await _settled()
    reports = await rig.completions()
    assert [r["child_session_key"] for r in reports] == [first_key]
    assert reports[0]["status"] == "succeeded" and reports[0]["attempt"] == 1
    assert not attempts.stale_attempt((await rig.manager.get_session(first_key)).origin, None)
    # Delivered once: announcing the same end again is refused by the report claim.
    (event,) = [e for e in rig.reported if e.child_session_key == first_key]
    await rig._announce(event)
    assert len(await rig.completions()) == 1


async def test_an_end_read_before_a_failed_retry_released_still_reports(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    first_key = (await rig.spawn(task="t"))["session_key"]
    await _until(lambda: first_key in rig.workers.started, "A to start")
    read_stale, resume = asyncio.Event(), asyncio.Event()
    read_row = subagent_announce._read_child_row

    async def _paused_read(key: str, **kwargs: Any) -> Any:
        row = await read_row(key, **kwargs)
        if key == first_key and not read_stale.is_set():
            # A's end has read its row as superseded; the release lands now.
            read_stale.set()
            await resume.wait()
        return row

    monkeypatch.setattr(subagent_announce, "_read_child_row", _paused_read)

    async def _a_ends_then_broken(*_args: Any, **_kwargs: Any) -> Any:
        rig.workers.gate(first_key).set()
        await read_stale.wait()
        raise ToolError("harness unavailable")

    monkeypatch.setattr(rig.runtime, "enqueue", _a_ends_then_broken)
    with pytest.raises(ToolError, match="harness unavailable"):
        await rig.spawn(retry_of=first_key)
    resume.set()

    await _until(lambda: any(e.child_session_key == first_key for e in rig.reported), "A's end")
    await _settled()
    assert [r["child_session_key"] for r in await rig.completions()] == [first_key]


async def test_an_end_held_while_the_retry_starts_is_dropped_once_it_started(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    first_key = (await rig.spawn(task="t"))["session_key"]
    await _until(lambda: first_key in rig.workers.started, "A to start")
    enqueue = rig.runtime.enqueue

    async def _a_ends_then_started(*args: Any, **kwargs: Any) -> Any:
        rig.workers.gate(first_key).set()
        await _until(lambda: any(e.child_session_key == first_key for e in rig.reported), "A")
        return await enqueue(*args, **kwargs)

    monkeypatch.setattr(rig.runtime, "enqueue", _a_ends_then_started)
    second_key = (await rig.spawn(retry_of=first_key))["session_key"]
    monkeypatch.setattr(rig.runtime, "enqueue", enqueue)

    await _settled()
    assert await rig.completions() == []
    assert str((await rig.manager.get_session(first_key)).status) != "running"
    rig.workers.gate(second_key).set()
    await _until(lambda: any(e.child_session_key == second_key for e in rig.reported), "B's end")
    assert [r["child_session_key"] for r in await rig.completions()] == [second_key]


@pytest.mark.parametrize(
    "point", ["write_previous", "retried_by", "read_left", "write_left", "stop_left"]
)
async def test_a_second_cancel_during_the_release_loses_nothing(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch, point: str
) -> None:
    """Stop pressed again while a failed retry is being released, at each of its awaits."""
    from agentos.tools.builtin import spawn_retry

    first_key = (await rig.spawn(task="t"))["session_key"]
    await _until(lambda: first_key in rig.workers.started, "A to start")
    first_id = attempts.attempt_of((await rig.manager.get_session(first_key)).origin)["id"]
    releasing, reached, proceed = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def _pause(here: str) -> None:
        if releasing.is_set() and here == point and not reached.is_set():
            reached.set()
            await proceed.wait()

    write_attempt, retried_by = spawn_retry.write_attempt, attempts.retried_by
    get_session, stop_attempt = rig.manager.get_session, spawn_retry._stop_attempt

    async def _write(mgr: Any, key: str, record: dict[str, Any]) -> None:
        await _pause("write_previous" if key == first_key else "write_left")
        await write_attempt(mgr, key, record)

    async def _retried_by(*args: Any) -> Any:
        await _pause("retried_by")
        return await retried_by(*args)

    async def _get_session(key: str, *args: Any, **kwargs: Any) -> Any:
        if key not in (first_key, MAIN):
            await _pause("read_left")
        return await get_session(key, *args, **kwargs)

    async def _stop(*args: Any, **kwargs: Any) -> None:
        await _pause("stop_left")
        await stop_attempt(*args, **kwargs)

    monkeypatch.setattr(spawn_retry, "write_attempt", _write)
    monkeypatch.setattr(attempts, "retried_by", _retried_by)
    monkeypatch.setattr(rig.manager, "get_session", _get_session)
    monkeypatch.setattr(spawn_retry, "_stop_attempt", _stop)
    enqueue = rig.runtime.enqueue

    async def _a_ends_then_started_then_broken(*args: Any, **kwargs: Any) -> Any:
        # A ends while its retry starts (held); the retry's child starts; the spawn fails.
        rig.workers.gate(first_key).set()
        await _until(lambda: any(e.child_session_key == first_key for e in rig.reported), "A")
        await enqueue(*args, **kwargs)
        releasing.set()
        raise ToolError("failed after the child started")

    monkeypatch.setattr(rig.runtime, "enqueue", _a_ends_then_started_then_broken)
    spawning = asyncio.create_task(rig.spawn(retry_of=first_key))
    await asyncio.wait_for(reached.wait(), 30)
    spawning.cancel()
    with pytest.raises(asyncio.CancelledError):
        await spawning
    proceed.set()
    monkeypatch.setattr(rig.runtime, "enqueue", enqueue)
    while spawn_retry._releases:
        await asyncio.gather(*spawn_retry._releases)
    await _settled()

    # A's result reached the parent once; nothing is held for it any more.
    assert [r["child_session_key"] for r in await rig.completions()] == [first_key]
    assert first_id not in attempts._PENDING_RETRIES
    # A is current and open again, and may be retried; the failed retry's child is fenced.
    assert not attempts.stale_attempt((await rig.manager.get_session(first_key)).origin, None)
    assert await rig.manager.is_open(first_key)
    (left_key,) = [k for k in rig.workers.started if k != first_key]
    assert attempts.stale_attempt((await rig.manager.get_session(left_key)).origin, None)
    rig.workers.gate(left_key).set()
    assert (await rig.spawn(retry_of=first_key))["attempt"] == 2


@pytest.mark.parametrize(
    "point", ["drop_held", "write_previous", "stop_previous", "close_previous"]
)
async def test_a_cancel_while_a_started_retry_is_finished_loses_nothing(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch, point: str
) -> None:
    """The parent's call is cancelled after the retry started, at each finish await."""
    from agentos.tools.builtin import spawn_retry

    first_key = (await rig.spawn(task="t"))["session_key"]
    await _until(lambda: first_key in rig.workers.started, "A to start")
    first_id = attempts.attempt_of((await rig.manager.get_session(first_key)).origin)["id"]
    finishing, reached, proceed = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def _pause(here: str) -> None:
        if finishing.is_set() and here == point and not reached.is_set():
            reached.set()
            await proceed.wait()

    write_attempt = spawn_retry.write_attempt
    run_held, stop_attempt, close_attempt = (
        spawn_retry._run_held,
        spawn_retry._stop_attempt,
        spawn_retry._close_attempt,
    )

    async def _write(mgr: Any, key: str, record: dict[str, Any]) -> None:
        if key == first_key:
            await _pause("write_previous")
        await write_attempt(mgr, key, record)

    async def _drop(step: Any, previous_key: str) -> None:
        await _pause("drop_held")
        await run_held(step, previous_key)

    async def _stop(*args: Any, **kwargs: Any) -> None:
        await _pause("stop_previous")
        await stop_attempt(*args, **kwargs)

    async def _close(*args: Any, **kwargs: Any) -> None:
        await _pause("close_previous")
        await close_attempt(*args, **kwargs)

    monkeypatch.setattr(spawn_retry, "write_attempt", _write)
    monkeypatch.setattr(spawn_retry, "_run_held", _drop)
    monkeypatch.setattr(spawn_retry, "_stop_attempt", _stop)
    monkeypatch.setattr(spawn_retry, "_close_attempt", _close)
    enqueue = rig.runtime.enqueue

    async def _started(*args: Any, **kwargs: Any) -> Any:
        if point == "drop_held":
            # A ends while its retry starts, so its end is held for the finish to drop.
            rig.workers.gate(first_key).set()
            await _until(lambda: any(e.child_session_key == first_key for e in rig.reported), "A")
            assert await rig.completions() == []  # held, not reported
        result = await enqueue(*args, **kwargs)
        finishing.set()
        return result

    monkeypatch.setattr(rig.runtime, "enqueue", _started)
    spawning = asyncio.create_task(rig.spawn(retry_of=first_key))
    await asyncio.wait_for(reached.wait(), 30)
    spawning.cancel()
    with pytest.raises(asyncio.CancelledError):
        await spawning
    proceed.set()
    monkeypatch.setattr(rig.runtime, "enqueue", enqueue)
    while getattr(spawn_retry, "_finishes", None):
        await asyncio.gather(*spawn_retry._finishes)
    await _settled()
    await _until(lambda: len([k for k in rig.workers.started if k != first_key]) == 1, "B to start")
    (second_key,) = [k for k in rig.workers.started if k != first_key]

    # The replaced attempt was still named, stopped and closed; its end is not reported.
    record = attempts.attempt_of((await rig.manager.get_session(first_key)).origin)
    assert record is not None and record["superseded_by_session"] == second_key
    assert first_id not in attempts._PENDING_RETRIES
    assert not await rig.manager.is_open(first_key)
    assert await rig.manager.is_open(second_key)
    await _until(lambda: any(e.child_session_key == first_key for e in rig.reported), "A's end")
    assert str((await rig.manager.get_session(first_key)).status) != "running"
    assert await rig.completions() == []
    rig.workers.gate(second_key).set()
    await _until(lambda: any(e.child_session_key == second_key for e in rig.reported), "B's end")
    assert [r["child_session_key"] for r in await rig.completions()] == [second_key]


@pytest.mark.parametrize("starts", [True, False], ids=["retry-started", "retry-failed"])
async def test_replaying_a_held_end_after_a_restart_neither_resurrects_nor_repeats_it(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch, starts: bool
) -> None:
    """The next boot announces A's end again (a sweep, an outbox replay): rows decide."""
    first_key = (await rig.spawn(task="t"))["session_key"]
    await _until(lambda: first_key in rig.workers.started, "A to start")
    enqueue = rig.runtime.enqueue

    async def _a_ends_then_outcome(*args: Any, **kwargs: Any) -> Any:
        rig.workers.gate(first_key).set()
        await _until(lambda: any(e.child_session_key == first_key for e in rig.reported), "A")
        if not starts:
            raise ToolError("harness unavailable")
        return await enqueue(*args, **kwargs)

    monkeypatch.setattr(rig.runtime, "enqueue", _a_ends_then_outcome)
    if starts:
        second_key = (await rig.spawn(retry_of=first_key))["session_key"]
    else:
        with pytest.raises(ToolError, match="harness unavailable"):
            await rig.spawn(retry_of=first_key)
    monkeypatch.setattr(rig.runtime, "enqueue", enqueue)
    await _settled()
    before = [r["child_session_key"] for r in await rig.completions()]
    assert before == ([] if starts else [first_key])

    # A restart: nothing of this process's attempt state is left.
    monkeypatch.setattr(attempts, "_SUPERSEDED", set())
    monkeypatch.setattr(attempts, "_RETRY_OUTCOMES", {})
    monkeypatch.setattr(attempts, "_PENDING_RETRIES", {})
    (event,) = [e for e in rig.reported if e.child_session_key == first_key]
    await rig._announce(event)
    assert [r["child_session_key"] for r in await rig.completions()] == before
    if starts:
        rig.workers.gate(second_key).set()


async def test_a_started_retry_closes_the_replaced_attempt_to_messages(rig: _Rig) -> None:
    from agentos.session_messaging import queue_modes, service
    from agentos.session_messaging.errors import SessionNotOpenError

    first_key = (await rig.spawn(task="t"))["session_key"]
    rig.workers.gate(first_key).set()
    await _until(lambda: any(e.child_session_key == first_key for e in rig.reported), "A's end")
    assert await rig.manager.is_open(first_key)

    second_key = (await rig.spawn(retry_of=first_key))["session_key"]

    assert not await rig.manager.is_open(first_key)
    assert await rig.manager.is_open(second_key)
    with pytest.raises(SessionNotOpenError, match="is closed and takes no new messages"):
        await service.send(
            sessions=rig.manager,
            runtime=rig.runtime,
            session_key=first_key,
            message="one more thing",
            authority=None,
        )
    # Driving its turn is refused too, by a sender that could control it.
    for mode in (queue_modes.STEER, queue_modes.PREEMPT):
        with pytest.raises(SessionNotOpenError, match="is closed and takes no new messages"):
            await service.send(
                sessions=rig.manager,
                runtime=rig.runtime,
                session_key=first_key,
                message="change course",
                authority=None,
                mode=mode,
                control=queue_modes.Control(allowed=True, ancestor=True),
            )
    assert rig.workers.started.count(first_key) == 1


async def test_a_message_queued_on_the_replaced_attempt_never_runs_there(rig: _Rig) -> None:
    from agentos.session_messaging import service

    first_key = (await rig.spawn(task="t"))["session_key"]
    await _until(lambda: first_key in rig.workers.started, "A to start")
    # Queued behind A's running turn, before the retry replaces A.
    sent = await service.send(
        sessions=rig.manager,
        runtime=rig.runtime,
        session_key=first_key,
        message="and one more thing",
        authority=None,
    )
    assert sent.task_id is not None

    second_key = (await rig.spawn(retry_of=first_key))["session_key"]
    await _until(lambda: second_key in rig.workers.started, "B to start")
    await _until(lambda: not rig.runtime.active_task_ids(first_key), "A's work to end")
    assert rig.workers.started.count(first_key) == 1
    rig.workers.gate(second_key).set()
    await _until(lambda: any(e.child_session_key == second_key for e in rig.reported), "B's end")
    assert [r["child_session_key"] for r in await rig.completions()] == [second_key]


_REPLACED = "was replaced by a retry and takes no new messages"


async def _message(rig: _Rig, key: str, **kwargs: Any) -> Any:
    from agentos.session_messaging import service

    return await service.send(
        sessions=rig.manager,
        runtime=rig.runtime,
        session_key=key,
        message=kwargs.pop("message", "one more thing"),
        authority=None,
        **kwargs,
    )


async def _refused_in_every_mode(rig: _Rig, key: str) -> None:
    from agentos.session_messaging import queue_modes
    from agentos.session_messaging.errors import SessionNotOpenError

    with pytest.raises(SessionNotOpenError, match=_REPLACED):
        await _message(rig, key)
    for mode in (queue_modes.STEER, queue_modes.PREEMPT):
        with pytest.raises(SessionNotOpenError, match=_REPLACED):
            await _message(
                rig, key, mode=mode, control=queue_modes.Control(allowed=True, ancestor=True)
            )


async def test_a_message_sent_while_the_retry_spawns_never_starts_a_turn_on_the_old_attempt(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    first_key = (await rig.spawn(task="t"))["session_key"]
    rig.workers.gate(first_key).set()
    await _until(lambda: any(e.child_session_key == first_key for e in rig.reported), "A's end")
    enqueue = rig.runtime.enqueue

    async def _message_then_spawn(*args: Any, **kwargs: Any) -> Any:
        # A peer writes to the idle A while B is being spawned.
        await _refused_in_every_mode(rig, first_key)
        return await enqueue(*args, **kwargs)

    monkeypatch.setattr(rig.runtime, "enqueue", _message_then_spawn)
    second_key = (await rig.spawn(retry_of=first_key))["session_key"]
    monkeypatch.setattr(rig.runtime, "enqueue", enqueue)

    await _until(lambda: second_key in rig.workers.started, "B to start")
    assert rig.workers.started.count(first_key) == 1


async def test_a_replaced_attempt_whose_close_fails_still_takes_no_message(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    first_key = (await rig.spawn(task="t"))["session_key"]
    rig.workers.gate(first_key).set()
    await _until(lambda: any(e.child_session_key == first_key for e in rig.reported), "A's end")

    async def _broken_close(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("close failed")

    monkeypatch.setattr(rig.manager, "close_session", _broken_close)
    await rig.spawn(retry_of=first_key)

    assert await rig.manager.is_open(first_key)  # the close failed: its row stays open
    await _refused_in_every_mode(rig, first_key)
    # As after a restart: only the persisted mark is left.
    attempts._SUPERSEDED.clear()
    await _refused_in_every_mode(rig, first_key)
    assert rig.workers.started.count(first_key) == 1


async def test_a_released_retry_leaves_the_old_attempt_taking_messages_again(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    first_key = (await rig.spawn(task="t"))["session_key"]
    rig.workers.gate(first_key).set()
    await _until(lambda: any(e.child_session_key == first_key for e in rig.reported), "A's end")

    async def _refused_then_broken(*_args: Any, **_kwargs: Any) -> Any:
        # Refused while the retry may still start: the sender is told.
        await _refused_in_every_mode(rig, first_key)
        raise ToolError("harness unavailable")

    enqueue = rig.runtime.enqueue
    monkeypatch.setattr(rig.runtime, "enqueue", _refused_then_broken)
    with pytest.raises(ToolError, match="harness unavailable"):
        await rig.spawn(retry_of=first_key)
    monkeypatch.setattr(rig.runtime, "enqueue", enqueue)
    await _settled()

    sent = await _message(rig, first_key, message="carry on")
    assert sent.status == "queued" and sent.task_id
    await _until(lambda: rig.workers.started.count(first_key) == 2, "A's second turn")


def test_max_retries_defaults_to_three_and_is_the_operators() -> None:
    from agentos.config_roots import AGENT_REFUSED_CONFIG_ROOTS, UNBOUND_REFUSED_CONFIG_ROOTS

    assert SubagentsGatewayConfig().max_retries == 3
    assert "subagents.max_retries" in AGENT_REFUSED_CONFIG_ROOTS
    assert "subagents.max_retries" in UNBOUND_REFUSED_CONFIG_ROOTS


@pytest.mark.parametrize(
    ("payload", "outcome"),
    [
        ({"status": "succeeded"}, "succeeded"),
        ({"status": "failed"}, "failed"),
        ({"status": "timeout"}, "failed"),
        ({"status": "cancelled"}, "failed"),
        ({"status": "abandoned"}, "failed"),
        # Written before ``outcome`` existed: derived from the status.
        ({}, "failed"),
        # A payload's own outcome wins.
        ({"status": "succeeded", "outcome": "failed"}, "failed"),
        ({"status": "failed", "outcome": "bogus"}, "failed"),
    ],
)
def test_completion_outcome_is_normalized(payload: dict[str, Any], outcome: str) -> None:
    assert attempts.completion_outcome(payload) == outcome


def test_an_event_payload_carries_outcome_and_attempt() -> None:
    event = SubagentCompletionEvent(
        parent_session_key=MAIN,
        child_session_key="agent:main:subagent:c1",
        task_id="t1",
        status=AgentTaskStatus.FAILED,
        terminal_reason="error",
        attempt_id="a1",
    )
    payload = event.to_payload()

    assert payload["outcome"] == "failed" and payload["attempt_id"] == "a1"
    wake = _format_parent_wake_message(
        "p1", [{**payload, "attempt": 2, "retry_of": "agent:main:subagent:c0"}]
    )
    assert "outcome=failed" in wake
    assert "attempt=2 (retry_of=agent:main:subagent:c0)" in wake


def test_the_outcome_cache_drops_its_oldest_and_never_a_pending_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(attempts, "_OUTCOMES_MAX", 3)
    monkeypatch.setattr(attempts, "_RETRY_OUTCOMES", {})
    monkeypatch.setattr(attempts, "_PENDING_RETRIES", {})
    attempts.retry_pending("still-starting")
    for name in ("a", "b", "c", "d"):
        attempts.retry_pending(name)
        attempts.retry_released(name)
    # Only the oldest went; the retry still starting holds what arrives for it.
    assert attempts.hold_completion("a", object()) is None
    assert [attempts.hold_completion(n, object()) for n in "bcd"] == [attempts.RELEASED] * 3
    assert attempts.hold_completion("still-starting", object()) == attempts.HELD
    attempts.retry_started("still-starting")
    assert attempts.hold_completion("b", object()) is None
    assert attempts.hold_completion("still-starting", object()) == attempts.STARTED


def test_stale_attempt_rules() -> None:
    current = {"attempt": {"id": "a2", "number": 2}}
    replaced = {"attempt": {"id": "a1", "number": 1, "superseded_by": "a2"}}

    assert not attempts.stale_attempt(current, "a2")
    assert not attempts.stale_attempt(current, None)
    assert attempts.stale_attempt(current, "a1")
    assert attempts.stale_attempt(replaced, None)
    # Rows and runs from before attempts existed are never fenced.
    assert not attempts.stale_attempt({"kind": "subagent"}, "a1")
    assert not attempts.stale_attempt(None, None)


async def test_storage_writes_one_origin_key_without_touching_the_rest(
    storage: SessionStorage,
) -> None:
    manager = SessionManager(storage)
    await manager.create(session_key="agent:main:subagent:x", origin={"kind": "subagent"})

    assert await storage.set_session_origin_key("agent:main:subagent:x", "attempt", {"id": "a"})
    row = await manager.get_session("agent:main:subagent:x")
    assert row.origin == {"kind": "subagent", "attempt": {"id": "a"}}
    assert await storage.set_session_origin_key("agent:main:subagent:x", "attempt", None)
    row = await manager.get_session("agent:main:subagent:x")
    assert row.origin == {"kind": "subagent"}
    assert not await storage.set_session_origin_key("agent:main:subagent:gone", "attempt", {})
    with pytest.raises(ValueError):
        await storage.set_session_origin_key("agent:main:subagent:x", "a.b", 1)


async def test_a_lost_superseded_mark_still_fences_the_old_attempt(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def _cannot_stop(*_args: Any, **_kwargs: Any) -> list[str]:
        return []

    monkeypatch.setattr(run_abort, "stop_child_sessions", _cannot_stop)
    first_key = (await rig.spawn(task="audit"))["session_key"]
    await _until(lambda: first_key in rig.workers.started, "the first attempt to start")
    before = dict((await rig.manager.get_session(first_key)).origin)
    second_key = (await rig.spawn(retry_of=first_key))["session_key"]

    # A whole-row write from a read taken before the retry, then a restart.
    await rig.manager.update(first_key, origin=before)
    monkeypatch.setattr(attempts, "_SUPERSEDED", set())
    assert not attempts.stale_attempt((await rig.manager.get_session(first_key)).origin, None)

    with pytest.raises(ToolError, match=f"already retried; retry the latest attempt, {second_key}"):
        await rig.spawn(retry_of=first_key)
    rig.workers.gate(first_key).set()
    await _until(lambda: any(e.child_session_key == first_key for e in rig.reported), "A's end")
    assert await rig.completions() == []


async def test_recording_blocked_tools_keeps_a_retrys_mark(rig: _Rig) -> None:
    from agentos.tools.refusals import note_refusal, take_refusals

    first_key = (await rig.spawn(task="t"))["session_key"]
    stale_row = await rig.manager.get_session(first_key)
    second_key = (await rig.spawn(retry_of=first_key))["session_key"]
    note_refusal(first_key, "exec_command", "denied")
    event = SubagentCompletionEvent(
        parent_session_key=MAIN,
        child_session_key=first_key,
        task_id="t1",
        status=AgentTaskStatus.FAILED,
        terminal_reason="failed",
    )
    try:
        blocked = await subagent_announce._record_blocked_tools(
            event, stale_row, session_manager=rig.manager
        )
    finally:
        take_refusals(first_key)
    assert [entry["tool"] for entry in blocked] == ["exec_command"]
    origin = (await rig.manager.get_session(first_key)).origin
    record = attempts.attempt_of(origin)
    assert record is not None and record["superseded_by_session"] == second_key
    assert origin[subagent_announce.BLOCKED_TOOLS_KEY] == blocked


async def test_a_failed_release_write_strands_neither_messages_nor_a_new_retry(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 2 of #4293: the release's row write fails, the persisted mark stays.

    The attempt is current again in this process, so it takes messages and a
    fresh retry even though its row still says a retry replaced it. The child
    the failed spawn left is still fenced and closed.
    """
    from agentos.tools.builtin import spawn_retry

    first_key = (await rig.spawn(task="t"))["session_key"]
    rig.workers.gate(first_key).set()
    await _until(lambda: any(e.child_session_key == first_key for e in rig.reported), "A's end")
    releasing = asyncio.Event()
    write_attempt = spawn_retry.write_attempt

    async def _write(mgr: Any, key: str, record: dict[str, Any]) -> None:
        if releasing.is_set() and key == first_key:
            releasing.clear()  # the clearing write fails once; later writes land
            raise RuntimeError("row write failed")
        await write_attempt(mgr, key, record)

    monkeypatch.setattr(spawn_retry, "write_attempt", _write)
    enqueue = rig.runtime.enqueue

    async def _broken(*_args: Any, **_kwargs: Any) -> Any:
        releasing.set()
        raise ToolError("harness unavailable")

    monkeypatch.setattr(rig.runtime, "enqueue", _broken)
    with pytest.raises(ToolError, match="harness unavailable"):
        await rig.spawn(retry_of=first_key)
    monkeypatch.setattr(rig.runtime, "enqueue", enqueue)
    while spawn_retry._releases:
        await asyncio.gather(*spawn_retry._releases)
    await _settled()

    # The mark is still persisted: only this process knows it was released.
    record = attempts.attempt_of((await rig.manager.get_session(first_key)).origin)
    assert record is not None and record.get("superseded_by")
    sent = await _message(rig, first_key, message="carry on")
    assert sent.status == "queued" and sent.task_id
    await _until(lambda: rig.workers.started.count(first_key) == 2, "A's second turn")
    assert (await rig.spawn(retry_of=first_key))["attempt"] == 2


async def test_the_boot_sweep_releases_a_mark_with_no_successor_and_heals_one_with(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Item 3 of #4293: a restart between claiming a retry and its outcome.

    The stranded mark (no successor row) is cleared at boot; a mark whose
    successor row exists only loses the finish's session name, which the
    sweep writes back -- that attempt stays refused. A failed spawn's own
    released row is never cleared.
    """
    from agentos.tools.builtin import spawn_retry

    sweep = getattr(spawn_retry, "release_stranded_superseded_marks", None)
    assert callable(sweep), "no boot sweep for stranded superseded marks"
    first_key = (await rig.spawn(task="t"))["session_key"]
    rig.workers.gate(first_key).set()
    await _until(lambda: any(e.child_session_key == first_key for e in rig.reported), "A's end")
    record = attempts.attempt_of((await rig.manager.get_session(first_key)).origin)
    assert record is not None
    await spawn_retry.write_attempt(
        rig.manager, first_key, {**record, "superseded_by": "attempt-gone"}
    )
    left_key = "agent:main:subagent:released-left"
    await rig.manager.create(
        session_key=left_key,
        spawned_by=MAIN,
        origin={
            "kind": "subagent",
            "attempt": {
                "id": "attempt-left",
                "number": 2,
                "retry_of": first_key,
                "released": True,
                "superseded_by": "released",
            },
        },
    )
    third_key = (await rig.spawn(task="u"))["session_key"]
    fourth_key = (await rig.spawn(retry_of=third_key))["session_key"]
    third = attempts.attempt_of((await rig.manager.get_session(third_key)).origin)
    assert third is not None and third["superseded_by_session"] == fourth_key
    await spawn_retry.write_attempt(
        rig.manager,
        third_key,
        {k: v for k, v in third.items() if k != "superseded_by_session"},
    )
    # A restart: nothing of this process's attempt state is left.
    monkeypatch.setattr(attempts, "_SUPERSEDED", set())
    monkeypatch.setattr(attempts, "_RETRY_OUTCOMES", {})
    monkeypatch.setattr(attempts, "_PENDING_RETRIES", {})

    assert await sweep(rig.manager) == 1

    first = attempts.attempt_of((await rig.manager.get_session(first_key)).origin)
    assert first is not None and "superseded_by" not in first
    third = attempts.attempt_of((await rig.manager.get_session(third_key)).origin)
    assert third is not None and third["superseded_by_session"] == fourth_key
    assert third.get("superseded_by")
    left = attempts.attempt_of((await rig.manager.get_session(left_key)).origin)
    assert left is not None and left["superseded_by"] == "released"
    # The stranded attempt is current again; the replaced and released ones refuse.
    sent = await _message(rig, first_key, message="carry on")
    assert sent.status == "queued" and sent.task_id
    await rig.manager.set_lifecycle(third_key, "open")  # as if its close had failed
    await _refused_in_every_mode(rig, third_key)
    await _refused_in_every_mode(rig, left_key)
    with pytest.raises(ToolError, match=f"already retried; retry the latest attempt, {fourth_key}"):
        await rig.spawn(retry_of=third_key)
    with pytest.raises(ToolError, match="already retried"):
        await rig.spawn(retry_of=left_key)
    assert (await rig.spawn(retry_of=first_key))["attempt"] == 2
    rig.workers.gate(fourth_key).set()


async def test_a_second_retry_claim_while_the_first_spawn_starts_is_refused(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The mark has no successor row yet while its spawn runs: still replaced."""
    first_key = (await rig.spawn(task="t"))["session_key"]
    rig.workers.gate(first_key).set()
    await _until(lambda: any(e.child_session_key == first_key for e in rig.reported), "A's end")
    enqueue = rig.runtime.enqueue

    async def _claim_again_then_spawn(*args: Any, **kwargs: Any) -> Any:
        with pytest.raises(ToolError, match="already retried"):
            await rig.spawn(retry_of=first_key)
        await _refused_in_every_mode(rig, first_key)
        return await enqueue(*args, **kwargs)

    monkeypatch.setattr(rig.runtime, "enqueue", _claim_again_then_spawn)
    second_key = (await rig.spawn(retry_of=first_key))["session_key"]
    monkeypatch.setattr(rig.runtime, "enqueue", enqueue)
    rig.workers.gate(second_key).set()


@pytest.mark.parametrize("clearing_fails", [False, True])
@pytest.mark.parametrize("cancels", [1, 2])
async def test_a_cancel_while_the_claim_writes_its_mark_strands_nothing(
    rig: _Rig, monkeypatch: pytest.MonkeyPatch, cancels: int, clearing_fails: bool
) -> None:
    """The mark's write lands although the call is cancelled, and no spawn follows."""
    from agentos.tools.builtin import spawn_retry

    first_key = (await rig.spawn(task="t"))["session_key"]
    rig.workers.gate(first_key).set()
    await _until(lambda: any(e.child_session_key == first_key for e in rig.reported), "A's end")
    write_attempt = spawn_retry.write_attempt
    marked, clearing, go_on = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def _write(mgr: Any, key: str, record: dict[str, Any]) -> None:
        if record.get("superseded_by"):
            await write_attempt(mgr, key, record)
            marked.set()
            await asyncio.Event().wait()  # until the cancel
        clearing.set()
        await go_on.wait()
        if clearing_fails:
            raise RuntimeError("row write failed")
        await write_attempt(mgr, key, record)

    monkeypatch.setattr(spawn_retry, "write_attempt", _write)
    call = asyncio.ensure_future(rig.spawn(retry_of=first_key))
    await marked.wait()
    call.cancel()
    await _until(clearing.is_set, "the mark being cleared")
    if cancels == 2:
        call.cancel()  # stop pressed twice: the clearing goes on by itself
    else:
        go_on.set()
    with pytest.raises(asyncio.CancelledError):
        await call
    go_on.set()
    while spawn_retry._releases:
        await asyncio.gather(*spawn_retry._releases)
    monkeypatch.setattr(spawn_retry, "write_attempt", write_attempt)

    record = attempts.attempt_of((await rig.manager.get_session(first_key)).origin)
    assert record is not None and ("superseded_by" in record) is clearing_fails
    sent = await _message(rig, first_key, message="carry on")
    assert sent.status == "queued" and sent.task_id
    await _until(lambda: rig.workers.started.count(first_key) == 2, "A's second turn")
    assert (await rig.spawn(retry_of=first_key))["attempt"] == 2
