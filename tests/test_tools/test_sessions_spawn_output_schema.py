"""``sessions_spawn(output_schema=...)``: stored on the child, told to the child, bounded."""

from __future__ import annotations

import json

import pytest

from agentos.tools import output_schema as os_
from agentos.tools.builtin import sessions as sessions_tool
from agentos.tools.types import ToolError, current_tool_context
from tests.test_tools.test_sessions_spawn_regressions import (
    _ConfigurableConfig,
    _ctx,
    _LegacyManagerNoRegistry,
    _StubTaskRuntime,
)

SCHEMA = {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}


@pytest.fixture(autouse=True)
def _wire():
    sessions_tool.set_gateway_config(_ConfigurableConfig())
    sessions_tool._spawn_locks.clear()
    yield
    sessions_tool.set_session_manager(None)
    sessions_tool.set_task_runtime(None)
    sessions_tool.set_gateway_config(None)
    sessions_tool._spawn_locks.clear()


async def _spawn(**kwargs):
    mgr = _LegacyManagerNoRegistry()
    appended: list[str] = []

    async def _append(key, **kw):
        appended.append(kw["content"])
        return True

    mgr.append_message = _append  # type: ignore[method-assign]
    sessions_tool.set_session_manager(mgr)
    sessions_tool.set_task_runtime(_StubTaskRuntime())
    token = current_tool_context.set(_ctx())
    try:
        result = await sessions_tool.sessions_spawn(**kwargs)
    finally:
        current_tool_context.reset(token)
    return mgr, appended, result


@pytest.mark.asyncio
async def test_schema_is_stored_on_the_child_and_told_to_it() -> None:
    mgr, appended, result = await _spawn(task="count things", output_schema=SCHEMA)
    assert json.loads(result)["status"] == "queued"
    origin = mgr.created[0]["origin"]
    assert origin[os_.ORIGIN_KEY] == SCHEMA
    assert origin["task"] == "count things"
    assert "count things" in appended[0] and "OUTPUT FORMAT" in appended[0]
    assert '"required"' in appended[0]


@pytest.mark.asyncio
async def test_schema_given_as_json_string_is_accepted() -> None:
    mgr, _, _ = await _spawn(task="t", output_schema=json.dumps(SCHEMA))
    assert mgr.created[0]["origin"][os_.ORIGIN_KEY] == SCHEMA


@pytest.mark.asyncio
async def test_no_schema_changes_nothing() -> None:
    mgr, appended, _ = await _spawn(task="t")
    assert os_.ORIGIN_KEY not in mgr.created[0]["origin"]
    assert "OUTPUT FORMAT" not in appended[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad",
    [{"type": "nonsense"}, "not json", {"$ref": "https://example.invalid/x"}, ["a"]],
)
async def test_bad_schema_is_refused_before_anything_is_created(bad) -> None:
    mgr = _LegacyManagerNoRegistry()
    sessions_tool.set_session_manager(mgr)
    sessions_tool.set_task_runtime(_StubTaskRuntime())
    token = current_tool_context.set(_ctx())
    try:
        with pytest.raises(ToolError):
            await sessions_tool.sessions_spawn(task="t", output_schema=bad)
    finally:
        current_tool_context.reset(token)
    assert mgr.created == []


class _HistoryMgr:
    def __init__(self, status: str) -> None:
        self.row = {
            "session_key": "agent:main:subagent:h1",
            "status": status,
            "spawned_by": "agent:caller:main",
            "origin": {"kind": "subagent", os_.ORIGIN_KEY: SCHEMA},
        }

    async def get_session(self, key):
        return self.row

    async def read_recent_transcript(self, key, limit):
        return [{"role": "assistant", "content": '{"n": 3}'}]

    async def list_sessions(self, **kwargs):
        return [self.row] if not kwargs.get("offset") else []

    async def get_current_session(self):
        return None


@pytest.mark.asyncio
async def test_sessions_history_and_subagents_list_expose_structured_result() -> None:
    from agentos.tools.builtin import agents as agents_tool

    sessions_tool.set_session_manager(_HistoryMgr("done"))
    token = current_tool_context.set(_ctx())
    try:
        history = json.loads(await sessions_tool.sessions_history("agent:main:subagent:h1"))
        listing = json.loads(await agents_tool.subagents(action="list"))
    finally:
        current_tool_context.reset(token)
    assert history["schema_valid"] is True and history["structured_result"] == {"n": 3}
    (row,) = listing["subagents"]
    assert row["schema_valid"] is True and row["structured_result"] == {"n": 3}


@pytest.mark.asyncio
async def test_running_child_has_no_verdict_yet() -> None:
    sessions_tool.set_session_manager(_HistoryMgr("running"))
    token = current_tool_context.set(_ctx())
    try:
        history = json.loads(await sessions_tool.sessions_history("agent:main:subagent:h1"))
    finally:
        current_tool_context.reset(token)
    assert "schema_valid" not in history
