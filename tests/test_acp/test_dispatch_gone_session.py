"""A queued coding-harness turn whose session was removed before it started.

Only the session row says that a turn belongs to a harness. Without the row the
turn used to fall through to the agent's own model, which then worked on a task
that was meant for the harness, with the agent's own tools.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
from types import SimpleNamespace
from typing import Any

import pytest
from acp_runtime_helpers import wait_until
from acp_s_fakes import FakeRuntime
from acp_s_harness import PARENT_KEY, acp_rig

from agentos.gateway.boot import TaskRuntimeStreamError, dispatch_task_runtime_turn
from agentos.gateway.config import GatewayConfig
from agentos.tools.builtin import sessions as sessions_tool


class _Turns:
    """Records the turns that reach the agent's own model."""

    def __init__(self) -> None:
        self.keys: list[str] = []

    async def run(self, _message: str, session_key: str, **_kwargs: Any) -> Any:
        self.keys.append(session_key)
        return
        yield


def _remove_before_enqueue(rig: Any) -> None:
    """The session is deleted while its spawn runs: no queued turn to cancel yet."""
    enqueue = rig.task_runtime.enqueue

    async def _enqueue(envelope: Any, *args: Any, **kwargs: Any) -> Any:
        await rig.sessions.delete(envelope.session_key)
        return await enqueue(envelope, *args, **kwargs)

    rig.task_runtime.enqueue = _enqueue


def _remove_before_dispatch(rig: Any) -> None:
    """Another process deletes the session as its turn starts: nothing cancels it here."""
    dispatch = rig.task_runtime._turn_handler

    async def _handler(run: Any) -> None:
        await rig.sessions._storage.delete_session(run.session_key)
        await dispatch(run)

    rig.task_runtime._turn_handler = _handler


_REMOVALS = pytest.mark.parametrize("remove", [_remove_before_enqueue, _remove_before_dispatch])


async def _completions(rig: Any) -> list[dict[str, Any]]:
    """What the parent was told; the announce runs just after the turn ends."""
    for _ in range(1000):
        rows = await rig.sessions.read_recent_transcript(PARENT_KEY, 20)
        found = [json.loads(r["content"]) for r in rows if r["role"] == "system"]
        if found:
            break
        await asyncio.sleep(0.01)
    return found


async def _spawn() -> str:
    out = json.loads(
        await sessions_tool.sessions_spawn(runtime="acp", task="fix the bug", acp_agent="claude")
    )
    return str(out["session_key"])


@_REMOVALS
async def test_spawn_whose_session_is_removed_before_its_turn_runs_no_model(
    tmp_path, remove: Any
) -> None:
    async with acp_rig(tmp_path, FakeRuntime()) as rig:
        rig.turn_runner = turns = _Turns()
        remove(rig)
        child = await _spawn()

        (told,) = await _completions(rig)
        assert turns.keys == []
        assert told["child_session_key"] == child
        assert told["status"] == "failed"
        assert told["terminal_reason"] == "session_removed"
        assert "did not run" in told["error_message"]


@_REMOVALS
async def test_parent_that_waits_is_woken_when_the_turn_did_not_run(tmp_path, remove: Any) -> None:
    async with acp_rig(tmp_path, FakeRuntime()) as rig:
        rig.turn_runner = turns = _Turns()
        sent: list[tuple[str, str]] = []

        async def _capture(session_key: str, message: str, **_kwargs: Any) -> Any:
            sent.append((session_key, message))
            return SimpleNamespace(task_id="wake")

        rig.task_runtime.send = _capture
        remove(rig)
        await _spawn()
        await sessions_tool.sessions_yield()

        assert await wait_until(lambda: bool(sent)), "parent was not woken"
        assert turns.keys == []
        ((key, message),) = sent
        assert key == PARENT_KEY
        assert "did not run" in message


def _run(session_key: str, run_kind: str) -> Any:
    from agentos.gateway.routing import RouteEnvelope, SourceKind
    from agentos.gateway.task_runtime import TaskRun

    return TaskRun(
        task_id="t",
        envelope=RouteEnvelope(
            source_kind=SourceKind.SYSTEM,
            source_name="test",
            agent_id="main",
            session_key=session_key,
        ),
        message="hello",
        attachments=[],
        queue_mode="followup",
        run_kind=run_kind,
    )


async def _dispatch(run: Any, session_manager: Any, tmp_path: Any) -> _Turns:
    turns = _Turns()

    async def _emit(*_args: Any) -> None:
        return None

    # The fake turn ends without a reply, which is an error of its own: only
    # whether the model was reached matters here.
    with contextlib.suppress(TaskRuntimeStreamError):
        await dispatch_task_runtime_turn(
            run,
            config=GatewayConfig(workspace_dir=str(tmp_path), state_dir=str(tmp_path / "state")),
            session_manager=session_manager,
            turn_runner=turns,
            event_emitter=_emit,
        )
    return turns


class _NoRows:
    async def get_session(self, _session_key: str) -> None:
        return None


@pytest.mark.parametrize(
    ("session_key", "run_kind"),
    [
        ("agent:main:acp:1234abcd", "session_turn"),  # a follow-up you typed there
        ("agent:main:acp:1234abcd", "acp"),
    ],
)
async def test_harness_turn_without_a_row_never_reaches_the_model(
    tmp_path, session_key: str, run_kind: str
) -> None:
    turns = await _dispatch(_run(session_key, run_kind), _NoRows(), tmp_path)
    assert turns.keys == []


@pytest.mark.parametrize(
    ("session_key", "run_kind", "session_manager"),
    [
        ("agent:main:main", "session_turn", _NoRows()),  # no row yet
        ("agent:main:subagent:1234abcd", "subagent", _NoRows()),
        ("agent:main:acp:1234abcd", "acp", None),  # nobody to ask
    ],
)
async def test_other_turns_without_a_row_run_as_before(
    tmp_path, session_key: str, run_kind: str, session_manager: Any
) -> None:
    turns = await _dispatch(_run(session_key, run_kind), session_manager, tmp_path)
    assert turns.keys == [session_key]
