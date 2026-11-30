"""Session goals through their surfaces: RPC, slash command, tool, hook, migration."""

from __future__ import annotations

import importlib.util
import json
import sqlite3
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from agentos import goals
from agentos.channels.command_replies import format_channel_success_reply
from agentos.engine.commands import DEFAULT_REGISTRY, Surface
from agentos.gateway.access import CHANNEL_RPC_METHODS, CONTROL_AND_CHANNEL
from agentos.gateway.boot import _make_task_session_lifecycle_listener
from agentos.gateway.config import GatewayConfig
from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.gateway.session_lifecycle import TaskLifecycleEvent
from agentos.session.models import AgentTaskStatus
from agentos.tools.builtin import goal as goal_tool
from agentos.tools.types import SafeToolError, ToolContext, current_tool_context
from tests.test_goals import KEY, FakeStorage, Harness, verdict


@pytest.fixture
def harness():
    h = Harness(FakeStorage())
    goals.set_goal_service(h.service)
    yield h
    goals.set_goal_service(None)


# -- slash command ------------------------------------------------------------


def test_goal_command_is_registered_for_cli_gateway_and_channels_only() -> None:
    cmd = DEFAULT_REGISTRY.find("/goal")
    assert cmd is not None
    assert cmd.surfaces == {Surface.CLI_GATEWAY, Surface.CHANNEL}
    assert "goal.command" in CHANNEL_RPC_METHODS


def test_goal_params_carry_the_raw_argument_text() -> None:
    cmd = DEFAULT_REGISTRY.find("/goal")
    assert cmd is not None
    execution = cmd.execution_for(Surface.CHANNEL)
    assert execution is not None and execution.rpc_params is not None

    class Env:
        session_key = KEY

    params = execution.rpc_params(Env(), "  ship it --max-turns 3 ")
    assert params == {"key": KEY, "args": "ship it --max-turns 3"}


def test_channel_reply_is_the_service_message() -> None:
    text = format_channel_success_reply(
        name="goal", method="goal.command", payload={"message": "Goal paused."}
    )
    assert text == "Goal paused."


# -- RPC ----------------------------------------------------------------------


async def _rpc(method: str, params: dict[str, Any]):
    ctx = RpcContext(conn_id="t", config=GatewayConfig())
    return await get_dispatcher().dispatch("r", method, params, ctx)


def test_rpc_audiences() -> None:
    entry = get_dispatcher().get_entry("goal.command")
    assert entry is not None and entry.audiences == CONTROL_AND_CHANNEL


async def test_rpc_set_show_pause_clear(harness: Harness) -> None:
    res = await _rpc("goal.command", {"key": KEY, "args": "ship it --max-turns 4"})
    assert res.ok and res.payload["goal"]["maxTurns"] == 4
    assert res.payload["goal"]["status"] == "active"
    assert len(harness.sent) == 1

    got = await _rpc("goal.get", {"key": KEY})
    assert got.ok and got.payload["goal"]["objective"] == "ship it"

    paused = await _rpc("goal.command", {"key": KEY, "args": "pause"})
    assert paused.ok and paused.payload["goal"]["status"] == "paused"

    cleared = await _rpc("goal.command", {"key": KEY, "args": "clear"})
    assert cleared.ok and cleared.payload["goal"] is None


async def test_rpc_bad_arguments_are_a_readable_error(harness: Harness) -> None:
    res = await _rpc("goal.command", {"key": KEY, "args": "--max-turns 0 x"})
    assert not res.ok and "at least 1" in res.error.message


async def test_rpc_without_a_service_says_so() -> None:
    goals.set_goal_service(None)
    res = await _rpc("goal.command", {"key": KEY, "args": ""})
    assert not res.ok and res.error.code == "goal.unavailable"


# -- agent tool ---------------------------------------------------------------


@pytest.fixture
def in_session():
    token = current_tool_context.set(ToolContext(session_key=KEY))
    yield
    current_tool_context.reset(token)


async def _tool(**kwargs: Any) -> dict[str, Any]:
    return json.loads(await goal_tool.goal(**kwargs))


async def test_tool_set_get_update_complete(harness: Harness, in_session: None) -> None:
    assert (await _tool(action="get"))["goal"] is None

    out = await _tool(action="set", objective="ship it", max_turns=500)
    assert out["goal"]["maxTurns"] == goals.HARD_MAX_TURNS
    assert harness.sent == []  # the running turn is the first one

    with pytest.raises(SafeToolError, match="already has an active goal"):
        await _tool(action="set", objective="another")

    out = await _tool(action="update", note="run the tests first")
    assert out["goal"]["nextStep"] == "run the tests first"

    out = await _tool(action="complete", summary="shipped")
    assert out["goal"]["status"] == "done"

    harness.service.on_turn_finished(KEY, succeeded=True)
    await harness.service.drain()
    assert harness.judged == []


async def test_tool_cannot_resume_or_clear(harness: Harness, in_session: None) -> None:
    for action in ("resume", "clear", "pause"):
        with pytest.raises(SafeToolError, match="action must be one of"):
            await _tool(action=action)


async def test_tool_errors_are_safe(harness: Harness, in_session: None) -> None:
    with pytest.raises(SafeToolError, match="no goal"):
        await _tool(action="complete")
    with pytest.raises(SafeToolError, match="needs an objective"):
        await _tool(action="update")


async def test_tool_without_a_service() -> None:
    goals.set_goal_service(None)
    token = current_tool_context.set(ToolContext(session_key=KEY))
    try:
        with pytest.raises(SafeToolError, match="not enabled"):
            await _tool(action="get")
    finally:
        current_tool_context.reset(token)


# -- lifecycle hook -----------------------------------------------------------


def _event(**kwargs: Any) -> TaskLifecycleEvent:
    base: dict[str, Any] = {
        "phase": "terminal",
        "session_key": KEY,
        "task_id": "t1",
        "task_status": AgentTaskStatus.SUCCEEDED,
        "run_kind": "session_turn",
    }
    base.update(kwargs)
    return TaskLifecycleEvent(**base)


class _Manager:
    async def get_session(self, _key: str) -> None:
        return None


async def _emit(*_args: Any, **_kwargs: Any) -> None:
    return None


@pytest.mark.parametrize(
    ("event_kwargs", "judged"),
    [
        ({}, True),
        ({"run_kind": "default"}, True),
        ({"run_kind": "cron_turn"}, False),
        ({"run_kind": "subagent"}, False),
        ({"phase": "running"}, False),
    ],
)
async def test_terminal_user_turns_reach_the_goal_loop(
    harness: Harness, event_kwargs: dict[str, Any], judged: bool
) -> None:
    await harness.service.set_goal(KEY, "ship it", start=False)
    harness.replies.append(verdict("done", "ok"))
    listener = _make_task_session_lifecycle_listener(
        session_manager=_Manager(), event_emitter=_emit, goal_service_ref=goals.get_goal_service
    )
    await listener(_event(**event_kwargs))
    await harness.service.drain()
    assert bool(harness.judged) is judged


async def test_failed_and_cancelled_statuses_are_forwarded(harness: Harness) -> None:
    await harness.service.set_goal(KEY, "ship it", start=False)
    listener = _make_task_session_lifecycle_listener(
        session_manager=_Manager(), event_emitter=_emit, goal_service_ref=goals.get_goal_service
    )
    await listener(_event(task_status=AgentTaskStatus.CANCELLED))
    await harness.service.drain()
    goal = await harness.service.get(KEY)
    assert goal is not None and goal.status == goals.PAUSED


# -- migration ----------------------------------------------------------------


def test_v017_creates_the_table_idempotently() -> None:
    path = Path(__file__).resolve().parents[1] / "migrations" / "V017__session_goals.py"
    spec = importlib.util.spec_from_file_location("v017_session_goals", path)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    with patch("yoyo.step", lambda apply, rollback: (apply, rollback)):
        spec.loader.exec_module(migration)
    conn = sqlite3.connect(":memory:")
    try:
        migration.apply_step(conn)
        migration.apply_step(conn)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(session_goals)")}
        assert columns == {"session_key", "goal", "updated_at"}
        migration.rollback_step(conn)
        assert (
            conn.execute("SELECT name FROM sqlite_master WHERE name='session_goals'").fetchall()
            == []
        )
    finally:
        conn.close()


async def test_deleting_a_session_removes_its_goal() -> None:
    from agentos.session.manager import SessionManager
    from agentos.session.storage import SessionStorage

    storage = SessionStorage(":memory:")
    await storage.connect()
    try:
        mgr = SessionManager(storage, inject_time_prefix=False)
        await mgr.create(KEY)
        await storage.put_session_goal(KEY, {"objective": "x", "status": "active"})
        await storage.delete_session(KEY)
        assert await storage.get_session_goal(KEY) is None
    finally:
        await storage.close()
