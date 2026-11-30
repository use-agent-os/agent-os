"""``[session_access]``: which sessions the session tools reach.

One helper decides for ``sessions_send``, ``sessions_list`` and
``sessions_history``. The defaults change nothing; the operator's CLI and web
console are exempt; a caller's own session and the sessions it spawned stay
reachable, and under ``self`` a child's cut-off answer can still be paged.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.gateway.config import GatewayConfig, SessionAccessConfig
from agentos.tools.builtin import sessions as sessions_tool
from agentos.tools.types import (
    CallerKind,
    SafeToolError,
    ToolContext,
    ToolError,
    current_tool_context,
)

OPS_MAIN = "agent:ops:main"
OPS_OTHER = "agent:ops:telegram:direct:42"
OPS_CHILD = "agent:ops:subagent:c1"
OPS_GRANDCHILD = "agent:ops:subagent:g1"
# A child ``ops`` spawned on another agent.
OPS_CROSS_CHILD = "agent:research:subagent:x1"
RESEARCH_MAIN = "agent:research:main"
WRITER_MAIN = "agent:writer:main"


def _row(key: str, agent_id: str, spawned_by: str | None = None) -> dict[str, Any]:
    return {
        "session_key": key,
        "agent_id": agent_id,
        "status": "running",
        "spawned_by": spawned_by,
        "parent_session_key": spawned_by,
    }


class _Node(SimpleNamespace):
    """A session row the way ``SessionManager.get_session`` returns one."""

    def model_dump(self, mode: str = "python") -> dict[str, Any]:
        return dict(vars(self))


class _Manager:
    has_agent_registry = True

    def __init__(self) -> None:
        self.rows = {
            row["session_key"]: row
            for row in (
                _row(OPS_MAIN, "ops"),
                _row(OPS_OTHER, "ops"),
                _row(OPS_CHILD, "ops", OPS_MAIN),
                _row(OPS_GRANDCHILD, "ops", OPS_CHILD),
                _row(OPS_CROSS_CHILD, "research", OPS_MAIN),
                _row(RESEARCH_MAIN, "research"),
                _row(WRITER_MAIN, "writer"),
            )
        }
        self.injected: list[str] = []

    async def get_session(self, key: str) -> Any:
        row = self.rows.get(key)
        return _Node(**row) if row is not None else None

    async def list_sessions(
        self,
        agent_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
        spawned_by: str | None = None,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        rows = [
            dict(row)
            for row in self.rows.values()
            if (agent_id is None or row["agent_id"] == agent_id)
            and (status is None or row["status"] == status)
            and (spawned_by is None or row["spawned_by"] == spawned_by)
        ]
        return rows[offset : offset + limit]

    async def read_recent_transcript(self, key: str, limit: int) -> list[dict[str, Any]]:
        return [{"role": "assistant", "content": f"hello from {key}"}]

    async def inject_message(self, key: str, message: str, provenance: str = "") -> bool:
        self.injected.append(key)
        return True

    async def get_agent_config(self, agent_id: str) -> dict | None:
        return {"id": agent_id}

    async def get_current_session(self) -> None:
        return None


@pytest.fixture
def manager(monkeypatch: pytest.MonkeyPatch) -> _Manager:
    mgr = _Manager()
    monkeypatch.setattr(sessions_tool, "_session_manager", mgr)
    monkeypatch.setattr(sessions_tool, "_task_runtime", None)
    return mgr


def _configure(monkeypatch: pytest.MonkeyPatch, **access: Any) -> None:
    config = GatewayConfig(session_access=SessionAccessConfig(**access))
    monkeypatch.setattr(sessions_tool, "_gateway_config", config)


def _ctx(
    caller_kind: CallerKind = CallerKind.AGENT,
    *,
    session_key: str = OPS_MAIN,
    agent_id: str = "ops",
) -> ToolContext:
    return ToolContext(session_key=session_key, agent_id=agent_id, caller_kind=caller_kind)


async def _as(ctx: ToolContext, coro_fn: Any, *args: Any, **kwargs: Any) -> Any:
    token = current_tool_context.set(ctx)
    try:
        return await coro_fn(*args, **kwargs)
    finally:
        current_tool_context.reset(token)


async def _history(ctx: ToolContext, key: str, **kwargs: Any) -> dict[str, Any]:
    return json.loads(await _as(ctx, sessions_tool.sessions_history, key, **kwargs))


async def _listed(ctx: ToolContext, **kwargs: Any) -> set[str]:
    rows = json.loads(await _as(ctx, sessions_tool.sessions_list, **kwargs))
    return {row["session_key"] for row in rows}


ALL_KEYS = {OPS_MAIN, OPS_OTHER, OPS_CHILD, OPS_GRANDCHILD, OPS_CROSS_CHILD, RESEARCH_MAIN}
ALL_KEYS |= {WRITER_MAIN}


# ── defaults reproduce today's behavior ─────────────────────────────────────


def test_defaults_are_the_permissive_behavior() -> None:
    access = GatewayConfig().session_access
    assert access == SessionAccessConfig()
    assert (access.visibility, access.agent_to_agent, access.allow_pairs) == ("all", True, [])
    assert "session_access" not in GatewayConfig().to_toml_dict()


@pytest.mark.asyncio
async def test_default_config_reaches_every_session(
    manager: _Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sessions_tool, "_gateway_config", GatewayConfig())
    ctx = _ctx()
    assert await _listed(ctx) == ALL_KEYS
    for key in ALL_KEYS:
        assert (await _history(ctx, key))["session_key"] == key
    await _as(ctx, sessions_tool.sessions_send, RESEARCH_MAIN, "hi")
    assert manager.injected == [RESEARCH_MAIN]


@pytest.mark.asyncio
async def test_no_gateway_config_behaves_like_the_defaults(
    manager: _Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sessions_tool, "_gateway_config", None)
    assert await _listed(_ctx()) == ALL_KEYS
    assert (await _history(_ctx(), WRITER_MAIN))["session_key"] == WRITER_MAIN


# ── visibility modes ────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_agent_visibility_hides_other_agents_but_keeps_own_children(
    manager: _Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(monkeypatch, visibility="agent")
    ctx = _ctx()
    assert await _listed(ctx) == {OPS_MAIN, OPS_OTHER, OPS_CHILD, OPS_GRANDCHILD, OPS_CROSS_CHILD}
    assert await _listed(ctx, agent_id="research") == {OPS_CROSS_CHILD}
    assert (await _history(ctx, OPS_OTHER))["session_key"] == OPS_OTHER
    # A child it spawned on another agent stays reachable.
    assert (await _history(ctx, OPS_CROSS_CHILD))["session_key"] == OPS_CROSS_CHILD
    with pytest.raises(ToolError, match="Session not found"):
        await _history(ctx, RESEARCH_MAIN)
    with pytest.raises(SafeToolError, match=r"session_access\.visibility is 'agent'"):
        await _as(ctx, sessions_tool.sessions_send, RESEARCH_MAIN, "hi")
    await _as(ctx, sessions_tool.sessions_send, OPS_CROSS_CHILD, "follow up")
    assert manager.injected == [OPS_CROSS_CHILD]


@pytest.mark.asyncio
async def test_tree_visibility_is_own_session_and_descendants(
    manager: _Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(monkeypatch, visibility="tree")
    ctx = _ctx()
    tree = {OPS_MAIN, OPS_CHILD, OPS_GRANDCHILD, OPS_CROSS_CHILD}
    assert await _listed(ctx) == tree
    for key in tree:
        assert (await _history(ctx, key))["session_key"] == key
    with pytest.raises(ToolError, match="Session not found"):
        await _history(ctx, OPS_OTHER)
    with pytest.raises(SafeToolError, match=r"visibility is 'tree'"):
        await _as(ctx, sessions_tool.sessions_send, OPS_OTHER, "hi")
    await _as(ctx, sessions_tool.sessions_send, OPS_GRANDCHILD, "hi")


@pytest.mark.asyncio
async def test_self_visibility_keeps_paging_a_childs_answer(
    manager: _Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(monkeypatch, visibility="self")
    ctx = _ctx()
    assert await _listed(ctx) == {OPS_MAIN}
    assert (await _history(ctx, OPS_MAIN))["session_key"] == OPS_MAIN
    with pytest.raises(ToolError, match="Session not found"):
        await _history(ctx, OPS_CHILD)
    with pytest.raises(SafeToolError, match=r"visibility is 'self'"):
        await _as(ctx, sessions_tool.sessions_send, OPS_CHILD, "hi")
    # The rest of a completion this session was already handed.
    page = await _history(ctx, OPS_CHILD, answer_offset=0)
    assert page["session_key"] == OPS_CHILD and "answer" in page
    with pytest.raises(ToolError, match="Session not found"):
        await _history(ctx, OPS_OTHER, answer_offset=0)


@pytest.mark.asyncio
@pytest.mark.parametrize("caller_kind", [CallerKind.CLI, CallerKind.WEB])
async def test_operator_callers_are_exempt(
    manager: _Manager, monkeypatch: pytest.MonkeyPatch, caller_kind: CallerKind
) -> None:
    _configure(monkeypatch, visibility="self", agent_to_agent=False)
    ctx = _ctx(caller_kind)
    assert await _listed(ctx) == ALL_KEYS
    assert (await _history(ctx, WRITER_MAIN))["session_key"] == WRITER_MAIN
    await _as(ctx, sessions_tool.sessions_send, WRITER_MAIN, "hi")
    assert manager.injected == [WRITER_MAIN]


@pytest.mark.asyncio
async def test_channel_callers_are_limited(
    manager: _Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(monkeypatch, visibility="agent")
    ctx = _ctx(CallerKind.CHANNEL, session_key=OPS_OTHER)
    with pytest.raises(ToolError, match="Session not found"):
        await _history(ctx, RESEARCH_MAIN)
    assert (await _history(ctx, OPS_MAIN))["session_key"] == OPS_MAIN


# ── agent-to-agent pair policy ──────────────────────────────────────────────


@pytest.mark.asyncio
async def test_agent_to_agent_off_refuses_cross_agent_reads_and_sends(
    manager: _Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(monkeypatch, agent_to_agent=False)
    ctx = _ctx()
    assert await _listed(ctx) == {OPS_MAIN, OPS_OTHER, OPS_CHILD, OPS_GRANDCHILD, OPS_CROSS_CHILD}
    with pytest.raises(ToolError, match="Session not found"):
        await _history(ctx, RESEARCH_MAIN)
    with pytest.raises(SafeToolError, match=r"session_access\.agent_to_agent is false"):
        await _as(ctx, sessions_tool.sessions_send, RESEARCH_MAIN, "hi")
    # Its own cross-agent child is still its own.
    await _as(ctx, sessions_tool.sessions_send, OPS_CROSS_CHILD, "follow up")
    assert (await _history(ctx, OPS_CROSS_CHILD))["session_key"] == OPS_CROSS_CHILD


@pytest.mark.asyncio
async def test_allow_pairs_admits_only_listed_pairs(
    manager: _Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(monkeypatch, allow_pairs=[["ops", "research"]])
    ctx = _ctx()
    assert WRITER_MAIN not in await _listed(ctx)
    assert RESEARCH_MAIN in await _listed(ctx)
    assert (await _history(ctx, RESEARCH_MAIN))["session_key"] == RESEARCH_MAIN
    await _as(ctx, sessions_tool.sessions_send, RESEARCH_MAIN, "hi")
    with pytest.raises(
        SafeToolError, match=r"session_access\.allow_pairs does not list \['ops', 'writer'\]"
    ):
        await _as(ctx, sessions_tool.sessions_send, WRITER_MAIN, "hi")
    with pytest.raises(ToolError, match="Session not found"):
        await _history(ctx, WRITER_MAIN)


@pytest.mark.asyncio
async def test_allow_pairs_wildcards(manager: _Manager, monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(monkeypatch, allow_pairs=[["*", "writer"]])
    ctx = _ctx()
    assert (await _history(ctx, WRITER_MAIN))["session_key"] == WRITER_MAIN
    with pytest.raises(ToolError, match="Session not found"):
        await _history(ctx, RESEARCH_MAIN)


def test_pair_denial_is_directional() -> None:
    access = SessionAccessConfig(allow_pairs=[["coordinator", "researcher"]])
    assert sessions_tool._pair_denial(access, "coordinator", "researcher") is None
    assert sessions_tool._pair_denial(access, "researcher", "coordinator") is not None
    assert sessions_tool._pair_denial(access, "researcher", "researcher") is None


def test_allow_pairs_are_validated_and_normalized() -> None:
    access = SessionAccessConfig(allow_pairs=[["Ops", "*"], ["ops", "*"]])
    assert access.allow_pairs == [["ops", "*"]]
    with pytest.raises(ValueError, match=r"\[from_agent, to_agent\]"):
        SessionAccessConfig(allow_pairs=[["ops"]])
    with pytest.raises(ValueError):
        SessionAccessConfig(visibility="everyone")  # type: ignore[arg-type]
