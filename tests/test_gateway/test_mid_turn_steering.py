"""Server-side pending inputs and mid-turn steering through the gateway RPCs.

Real ``TaskRuntime`` + dispatch + ``SessionManager`` (``gateway_turn_rig``);
the model is replaced by a runner that checks the steering queue the way the
agent loop does at a checkpoint.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from gateway_turn_rig import ScriptedRunner, turn_rig, wait_for

from agentos import run_kinds
from agentos.engine.steering import steering_for, take_steering
from agentos.engine.types import DoneEvent, TextDeltaEvent
from agentos.gateway.protocol import CAPABILITIES
from agentos.gateway.routing import build_subagent_route_envelope
from agentos.gateway.rpc import get_dispatcher
from agentos.provider import Message
from agentos.session.models import AgentTaskStatus


class SteerableRunner:
    """A turn that attaches to its steering queue, then takes one message on release."""

    def __init__(self, *, attach: bool = True, take: bool = True) -> None:
        self.attach = attach
        self.take = take
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.steered: list[str] = []
        self.no_capture: list[bool] = []
        self.steered_ids: list[str] = []
        self.after_take: Callable[[], Awaitable[None]] | None = None

    async def run(self, message: str, session_key: str, **kwargs: Any) -> AsyncIterator[Any]:
        self.calls.append((message, kwargs))
        source = steering_for(session_key) if self.attach else None
        yield TextDeltaEvent(text="working")
        self.started.set()
        await self.release.wait()
        if self.take:
            messages: list[Message] = []
            event = await take_steering(source, messages, self.steered_ids)
            if event is not None:
                self.steered.append(event.text)
                self.no_capture.append(event.no_memory_capture)
                yield event
                if self.after_take is not None:
                    await self.after_take()
        yield DoneEvent(text="done")


async def _send(rig: Any, message: str, **extra: Any) -> dict[str, Any]:
    params = {"sessionKey": rig.key, "message": message, **extra}
    res = await get_dispatcher().dispatch("s", "chat.send", params, rig.ctx(rig.live.conn_id))
    assert res.ok, res.error
    return dict(res.payload)


async def _call(rig: Any, method: str, params: dict[str, Any]) -> dict[str, Any]:
    res = await get_dispatcher().dispatch("c", method, params, rig.ctx(rig.live.conn_id))
    assert res.ok, res.error
    return dict(res.payload)


async def _user_rows(rig: Any) -> list[str]:
    return [e.content for e in await rig.sessions.get_transcript(rig.key) if e.role == "user"]


def test_capability_is_advertised() -> None:
    assert "mid-turn-steering" in CAPABILITIES


async def test_steer_send_joins_the_running_turn_and_lands_where_it_is_taken(
    tmp_path: Path,
) -> None:
    runner = SteerableRunner()
    async with turn_rig(tmp_path, runner) as rig:
        first = await _send(rig, "first")
        await asyncio.wait_for(runner.started.wait(), timeout=3)

        second = await _send(rig, "change of plan", queueMode="steer")
        history = await _call(rig, "chat.history", {"sessionKey": rig.key})
        rows_before_take = await _user_rows(rig)

        runner.release.set()
        await rig.runtime.wait(first["task_id"], timeout=3)
        steered = await rig.runtime.status(second["task_id"])
        rows_after = await _user_rows(rig)
        user_ids = [
            e.message_id for e in await rig.sessions.get_transcript(rig.key) if e.role == "user"
        ]
        history_after = await _call(rig, "chat.history", {"sessionKey": rig.key})

    assert second["queue_mode"] == "steer"
    assert second["task_id"] != first["task_id"]
    # Not in the transcript until the turn takes it; listed as pending meanwhile.
    assert rows_before_take == ["first"]
    [pending] = history["pending_inputs"]
    assert pending["task_id"] == second["task_id"]
    assert pending["text"] == "change of plan"
    assert pending["steer"] is True
    assert "message_id" not in pending
    # Taken by the running turn: one turn ran, the message is in it.
    assert runner.steered == ["change of plan"]
    assert len(runner.calls) == 1
    assert rows_after == ["first", "change of plan"]
    assert steered.status == AgentTaskStatus.SUCCEEDED
    assert steered.terminal_reason == "steered"
    assert history_after["pending_inputs"] == []
    # The row id the turn records (steered_entry_ids) is the transcript row.
    assert runner.steered_ids == [user_ids[1]]


async def _terminal_record(rig: Any, task_id: str, timeout: float = 15.0) -> Any:
    """The task's record once it is terminal in the store.

    ``TaskRuntime.wait`` returns as soon as the task leaves memory, which can be
    a moment before its terminal status is written; a slow runner sees
    ``running`` in that gap.
    """
    await rig.runtime.wait(task_id, timeout=timeout)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        record = await rig.runtime.status(task_id)
        if record.status != AgentTaskStatus.RUNNING or loop.time() > deadline:
            return record
        await asyncio.sleep(0.02)


async def test_steer_message_no_checkpoint_took_runs_as_the_next_turn(tmp_path: Path) -> None:
    runner = SteerableRunner(take=False)
    async with turn_rig(tmp_path, runner) as rig:
        first = await _send(rig, "first")
        await asyncio.wait_for(runner.started.wait(), timeout=3)
        second = await _send(rig, "afterthought", queueMode="steer")
        assert await _user_rows(rig) == ["first"]

        runner.release.set()
        await rig.runtime.wait(first["task_id"], timeout=3)
        await wait_for(lambda: len(runner.calls) == 2)
        record = await _terminal_record(rig, second["task_id"])
        rows = await _user_rows(rig)

    message, kwargs = runner.calls[1]
    assert message == "afterthought"
    assert kwargs.get("persisted_user_message_id")
    assert rows == ["first", "afterthought"]
    assert record.status == AgentTaskStatus.SUCCEEDED
    assert record.terminal_reason == "completed"


async def test_withdrawn_steer_message_leaves_no_trace(tmp_path: Path) -> None:
    runner = SteerableRunner()
    async with turn_rig(tmp_path, runner) as rig:
        first = await _send(rig, "first")
        await asyncio.wait_for(runner.started.wait(), timeout=3)
        second = await _send(rig, "never mind", queueMode="steer")

        answer = await _call(
            rig, "chat.abort", {"sessionKey": rig.key, "taskId": second["task_id"]}
        )
        history = await _call(rig, "chat.history", {"sessionKey": rig.key})
        runner.release.set()
        await rig.runtime.wait(first["task_id"], timeout=3)
        withdrawn = await rig.runtime.status(second["task_id"])
        first_record = await rig.runtime.status(first["task_id"])
        rows = await _user_rows(rig)

    assert answer["withdrawn"] is True
    assert answer["aborted"] == []
    assert history["pending_inputs"] == []
    assert runner.steered == []
    assert rows == ["first"]
    assert withdrawn.status == AgentTaskStatus.CANCELLED
    assert withdrawn.terminal_reason == "withdrawn"
    # Withdrawing one message does not stop the running turn.
    assert first_record.status == AgentTaskStatus.SUCCEEDED


async def test_withdrawn_follow_up_removes_its_user_row(tmp_path: Path) -> None:
    runner = SteerableRunner()
    async with turn_rig(tmp_path, runner) as rig:
        first = await _send(rig, "first")
        await asyncio.wait_for(runner.started.wait(), timeout=3)
        queued = await _send(rig, "later", queueMode="followup")
        history = await _call(rig, "chat.history", {"sessionKey": rig.key})
        rows_queued = await _user_rows(rig)

        answer = await _call(
            rig, "chat.abort", {"sessionKey": rig.key, "taskId": queued["task_id"]}
        )
        rows_withdrawn = await _user_rows(rig)
        runner.release.set()
        await rig.runtime.wait(first["task_id"], timeout=3)
        await asyncio.sleep(0.05)

    [pending] = history["pending_inputs"]
    assert pending["steer"] is False
    assert pending["message_id"]  # already in the transcript: clients dedupe on it
    assert rows_queued == ["first", "later"]
    assert answer["withdrawn"] is True
    assert answer["removed_message_id"] == pending["message_id"]
    assert rows_withdrawn == ["first"]
    assert len(runner.calls) == 1


async def test_abort_by_task_id_stops_only_the_running_turn(tmp_path: Path) -> None:
    runner = SteerableRunner()
    async with turn_rig(tmp_path, runner) as rig:
        first = await _send(rig, "first")
        await asyncio.wait_for(runner.started.wait(), timeout=3)
        queued = await _send(rig, "next", queueMode="followup")

        answer = await _call(rig, "chat.abort", {"sessionKey": rig.key, "taskId": first["task_id"]})
        stopped = await rig.runtime.wait(first["task_id"], timeout=3)
        await wait_for(lambda: len(runner.calls) == 2)
        runner.release.set()
        follow_up = await rig.runtime.wait(queued["task_id"], timeout=3)

    assert answer["aborted"] == [first["task_id"]]
    assert stopped.status == AgentTaskStatus.CANCELLED
    assert follow_up.status == AgentTaskStatus.SUCCEEDED


async def test_steer_into_a_turn_that_checks_no_queue_still_interrupts(tmp_path: Path) -> None:
    """A turn that never attached (a coding-harness turn) keeps steer = interrupt."""
    runner = ScriptedRunner(["working"])
    async with turn_rig(tmp_path, runner) as rig:
        first = await _send(rig, "first")
        await asyncio.wait_for(runner.streamed.wait(), timeout=3)
        second = await _send(rig, "replace it", queueMode="steer")
        runner.release.set()
        await rig.runtime.wait(second["task_id"], timeout=3)
        stopped = await rig.runtime.status(first["task_id"])
        rows = await _user_rows(rig)

    assert second["queue_mode"] == "interrupt"
    assert second["steer_fallback"] == "no_steerable_turn"
    assert stopped.status == AgentTaskStatus.CANCELLED
    assert rows == ["first", "replace it"]


async def test_send_without_an_explicit_steer_keeps_the_old_default(tmp_path: Path) -> None:
    """The session default (``steer``) still interrupts; only an explicit ask steers."""
    runner = SteerableRunner()
    async with turn_rig(tmp_path, runner) as rig:
        first = await _send(rig, "first")
        await asyncio.wait_for(runner.started.wait(), timeout=3)
        second = await _send(rig, "plain message")
        await wait_for(lambda: len(runner.calls) == 2)
        runner.release.set()
        await rig.runtime.wait(second["task_id"], timeout=3)
        stopped = await rig.runtime.status(first["task_id"])

    assert second["queue_mode"] == "interrupt"
    assert "steer_fallback" not in second  # it never asked to steer
    assert stopped.status == AgentTaskStatus.CANCELLED
    assert runner.steered == []
    assert runner.calls[1][0] == "plain message"


async def test_no_memory_capture_steer_still_joins_the_running_turn(tmp_path: Path) -> None:
    runner = SteerableRunner()
    async with turn_rig(tmp_path, runner) as rig:
        first = await _send(rig, "first")
        await asyncio.wait_for(runner.started.wait(), timeout=3)
        second = await _send(rig, "off the record", queueMode="steer", noMemoryCapture=True)
        runner.release.set()
        await rig.runtime.wait(first["task_id"], timeout=3)
        steered = await rig.runtime.status(second["task_id"])
        first_record = await rig.runtime.status(first["task_id"])

    assert second["queue_mode"] == "steer"
    assert "steer_fallback" not in second
    assert runner.steered == ["off the record"]
    assert runner.no_capture == [True]
    assert steered.terminal_reason == "steered"
    assert first_record.status == AgentTaskStatus.SUCCEEDED


@pytest.mark.parametrize("skips", [True, False])
async def test_a_no_memory_capture_steer_reaches_what_the_turn_then_spawns(
    tmp_path: Path, skips: bool
) -> None:
    runner = SteerableRunner()
    async with turn_rig(tmp_path, runner) as rig:
        children: list[bool] = []

        async def spawn(suffix: str) -> None:
            child = build_subagent_route_envelope(
                session_key=f"agent:main:subagent:{suffix}",
                parent_session_key=rig.key,
                agent_id="main",
                parent_task_id=first["task_id"],
            )
            handle = await rig.runtime.enqueue(child, "look it up", run_kind=run_kinds.SUBAGENT)
            record = await rig.runtime.status(handle.task_id)
            children.append(record.details["no_memory_capture"])

        first = await _send(rig, "first")
        await asyncio.wait_for(runner.started.wait(), timeout=3)
        await _send(rig, "off the record", queueMode="steer", noMemoryCapture=skips)
        await spawn("before")
        runner.after_take = lambda: spawn("after")
        runner.release.set()
        await rig.runtime.wait(first["task_id"], timeout=15)
        # A wake after the turn, or after a restart, reads the flag on its row.
        row = await _terminal_record(rig, first["task_id"])

    assert runner.steered == ["off the record"]
    # A child spawned before the message was taken is not affected by it.
    assert children == [False, skips]
    assert row.details["no_memory_capture"] is skips


async def test_a_failed_row_update_does_not_lose_the_steered_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = SteerableRunner()
    async with turn_rig(tmp_path, runner) as rig:
        first = await _send(rig, "first")
        await asyncio.wait_for(runner.started.wait(), timeout=3)
        running = rig.runtime._running_by_session[rig.key]
        await _send(rig, "off the record", queueMode="steer", noMemoryCapture=True)
        storage = rig.runtime._storage
        update = storage.update_agent_task

        async def failing(task_id: str, **fields: Any) -> Any:
            if task_id == first["task_id"] and set(fields) == {"details"}:
                raise OSError("disk full")
            return await update(task_id, **fields)

        monkeypatch.setattr(storage, "update_agent_task", failing)
        runner.release.set()
        await rig.runtime.wait(first["task_id"], timeout=15)

    assert runner.steered == ["off the record"]
    assert running.no_memory_capture is True


async def test_a_steer_from_another_sender_queues_behind_the_operators_turn(
    tmp_path: Path,
) -> None:
    """A message that may not steer the operator's turn must not cancel it either."""
    from agentos.tools.types import OperatorOrigin

    runner = SteerableRunner()
    async with turn_rig(tmp_path, runner) as rig:
        first = await _send(rig, "first")
        await asyncio.wait_for(runner.started.wait(), timeout=3)
        running = rig.runtime._running_by_session[rig.key]
        running.envelope.runtime_state.operator_origin = OperatorOrigin("console", "proof")

        second = await _send(rig, "someone else", queueMode="steer")

        assert second["queue_mode"] == "followup"
        assert second["steer_fallback"] == "operator_turn"
        stopped = await rig.runtime.status(first["task_id"])
        assert stopped.status == AgentTaskStatus.RUNNING, "the operator's turn was not cancelled"
        assert runner.steered == []

        runner.release.set()
        await rig.runtime.wait(first["task_id"], timeout=3)
        done = await rig.runtime.wait(second["task_id"], timeout=3)

    assert done.status == AgentTaskStatus.SUCCEEDED
    assert len(runner.calls) == 2
