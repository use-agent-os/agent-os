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
    ToolAuthority,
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


def test_pair_ids_are_normalized_before_matching() -> None:
    """A raw ``agent_id`` argument (``"Writer"``) matches the pair that names it."""
    access = SessionAccessConfig(allow_pairs=[["ops", "writer"]])
    assert sessions_tool._pair_denial(access, "Ops", "Writer") is None
    assert sessions_tool._pair_denial(access, "ops", " Research ") is not None


@pytest.mark.asyncio
async def test_spawn_normalizes_the_target_agent_before_the_pair_policy(
    manager: _Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(monkeypatch, allow_pairs=[["ops", "writer"]])
    await sessions_tool._check_cross_agent(
        manager, _ctx(), caller_agent_id="ops", target_agent_id="Writer", verb="spawn"
    )
    with pytest.raises(ToolError, match=r"allow_pairs does not list \['ops', 'research'\]"):
        await sessions_tool._check_cross_agent(
            manager, _ctx(), caller_agent_id="Ops", target_agent_id="Research", verb="spawn"
        )


# ── missing and hidden look the same ────────────────────────────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("visibility", "hidden", "missing"),
    [
        ("agent", RESEARCH_MAIN, "agent:research:does-not-exist"),
        ("tree", OPS_OTHER, "agent:ops:does-not-exist"),
        ("self", OPS_CHILD, "agent:ops:subagent:does-not-exist"),
    ],
)
async def test_a_hidden_session_answers_like_a_missing_one(
    manager: _Manager,
    monkeypatch: pytest.MonkeyPatch,
    visibility: str,
    hidden: str,
    missing: str,
) -> None:
    _configure(monkeypatch, visibility=visibility)
    ctx = _ctx()
    errors: dict[str, list[str]] = {"history": [], "send": [], "yield": []}
    for key in (hidden, missing):
        with pytest.raises(ToolError) as history:
            await _history(ctx, key)
        errors["history"].append(str(history.value).replace(key, "<key>"))
        with pytest.raises(SafeToolError) as send:
            await _as(ctx, sessions_tool.sessions_send, key, "hi")
        errors["send"].append(str(send.value).replace(key, "<key>"))
        with pytest.raises(ToolError) as yielded:
            await _as(ctx, sessions_tool.sessions_yield, key, timeout_seconds=0)
        errors["yield"].append(str(yielded.value).replace(key, "<key>"))
    for tool_name, (hidden_error, missing_error) in errors.items():
        assert hidden_error == missing_error, tool_name
    assert errors["send"][0] == "sessions_send cannot reach '<key>' from here: " + (
        f"session_access.visibility is '{visibility}'"
    )
    assert manager.injected == []


# ── subagent and cron callers ───────────────────────────────────────────────


@pytest.mark.asyncio
async def test_subagent_caller_under_self(
    manager: _Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(monkeypatch, visibility="self")
    ctx = _ctx(CallerKind.SUBAGENT, session_key=OPS_CHILD)
    assert await _listed(ctx) == {OPS_CHILD}
    assert (await _history(ctx, OPS_CHILD))["session_key"] == OPS_CHILD
    # Its own child's final answer pages; nothing else reads.
    assert "answer" in await _history(ctx, OPS_GRANDCHILD, answer_offset=0)
    for key in (OPS_GRANDCHILD, OPS_MAIN, OPS_OTHER):
        with pytest.raises(ToolError, match="Session not found"):
            await _history(ctx, key)
    with pytest.raises(SafeToolError, match="sessions it spawned"):
        await _as(ctx, sessions_tool.sessions_send, OPS_MAIN, "hi")


@pytest.mark.asyncio
async def test_cron_caller_under_self(manager: _Manager, monkeypatch: pytest.MonkeyPatch) -> None:
    _configure(monkeypatch, visibility="self")
    run_key = "cron:digest:run:abc"
    manager.rows[run_key] = _row(run_key, "ops")
    ctx = _ctx(CallerKind.CRON, session_key=run_key)
    assert await _listed(ctx) == {run_key}
    for key in (OPS_MAIN, OPS_OTHER, RESEARCH_MAIN):
        with pytest.raises(ToolError, match="Session not found"):
            await _history(ctx, key)
        with pytest.raises(ToolError, match="Session not found"):
            await _as(ctx, sessions_tool.sessions_yield, key, timeout_seconds=0)


# ── sessions_yield ──────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_yield_status_reaches_only_visible_sessions(
    manager: _Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(monkeypatch, visibility="agent")
    ctx = _ctx()
    status = json.loads(await _as(ctx, sessions_tool.sessions_yield, OPS_OTHER, timeout_seconds=0))
    assert status == {"session_key": OPS_OTHER, "status": "running", "waited": False}
    with pytest.raises(ToolError, match="Session not found"):
        await _as(ctx, sessions_tool.sessions_yield, RESEARCH_MAIN, timeout_seconds=0)
    # Operators and the defaults are unchanged.
    web = json.loads(
        await _as(
            _ctx(CallerKind.WEB), sessions_tool.sessions_yield, RESEARCH_MAIN, timeout_seconds=0
        )
    )
    assert web["session_key"] == RESEARCH_MAIN
    monkeypatch.setattr(sessions_tool, "_gateway_config", GatewayConfig())
    default = json.loads(
        await _as(ctx, sessions_tool.sessions_yield, RESEARCH_MAIN, timeout_seconds=0)
    )
    assert default["session_key"] == RESEARCH_MAIN


# ── session_pin ─────────────────────────────────────────────────────────────


class _PinManager(_Manager):
    def __init__(self) -> None:
        super().__init__()
        self.rows[RESEARCH_MAIN]["label"] = "quarterly report"
        self.rows[OPS_OTHER]["label"] = "quarterly plan"
        self.pinned: list[tuple[str, bool]] = []

    async def get_session(self, key: str) -> Any:
        node = await super().get_session(key)
        if node is not None:
            node.pinned_at = None
            node.derived_title = node.session_key
        return node

    async def set_session_pinned(self, key: str, pinned: bool) -> None:
        self.pinned.append((key, pinned))


@pytest.fixture
def pin_manager(monkeypatch: pytest.MonkeyPatch) -> _PinManager:
    mgr = _PinManager()
    monkeypatch.setattr(sessions_tool, "_session_manager", mgr)
    return mgr


async def _pin(ctx: ToolContext, session: str) -> dict[str, Any]:
    return json.loads(await _as(ctx, sessions_tool.session_pin, session=session))


@pytest.mark.asyncio
async def test_session_pin_resolves_only_visible_sessions(
    pin_manager: _PinManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(monkeypatch, visibility="agent")
    ctx = _ctx()
    # A name another agent's session carries is not confirmed, nor pinned.
    with pytest.raises(ToolError, match="No session matches 'quarterly report'"):
        await _pin(ctx, "quarterly report")
    with pytest.raises(ToolError, match="No session matches"):
        await _pin(ctx, RESEARCH_MAIN)
    # The prefix now matches one visible session instead of being ambiguous.
    assert (await _pin(ctx, "quarterly"))["session_key"] == OPS_OTHER
    # An ambiguity error names only visible sessions.
    with pytest.raises(ToolError, match="matches more than one session") as ambiguous:
        await _pin(ctx, "agent:")
    assert RESEARCH_MAIN not in str(ambiguous.value)
    assert WRITER_MAIN not in str(ambiguous.value)
    assert pin_manager.pinned == [(OPS_OTHER, True)]


@pytest.mark.asyncio
async def test_session_pin_is_unchanged_under_the_defaults(
    pin_manager: _PinManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sessions_tool, "_gateway_config", GatewayConfig())
    assert (await _pin(_ctx(), "quarterly report"))["session_key"] == RESEARCH_MAIN
    with pytest.raises(ToolError, match="matches more than one session"):
        await _pin(_ctx(), "quarterly")


# ── sessions_list pagination ────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_visible_rows_are_not_lost_behind_hidden_ones(
    manager: _Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(monkeypatch, allow_pairs=[["ops", "writer"]])
    hidden = {f"agent:research:s{i}": _row(f"agent:research:s{i}", "research") for i in range(60)}
    manager.rows = {**hidden, **manager.rows}
    listed = await _listed(_ctx(session_key=OPS_OTHER), limit=10)
    assert WRITER_MAIN in listed
    assert not any(key.startswith("agent:research:") for key in listed)
    assert len(await _listed(_ctx(session_key=OPS_OTHER), limit=3)) == 3


# ── session_search ──────────────────────────────────────────────────────────


class _SearchStorage:
    def __init__(self, manager: _Manager) -> None:
        self._manager = manager
        self.limits: list[int] = []

    async def get_session(self, key: str) -> Any:
        return await self._manager.get_session(key)

    async def search_transcript(
        self, query: str, session_id: str | None = None, limit: int = 20
    ) -> list[dict[str, Any]]:
        self.limits.append(limit)
        keys = [session_id] if session_id else list(self._manager.rows)
        return [
            {"session_key": key, "role": "user", "snippet": f"{query} in {key}", "created_at": ""}
            for key in keys
            if key in self._manager.rows
        ][:limit]


async def _search(storage: _SearchStorage, ctx: ToolContext, **kwargs: Any) -> dict[str, Any]:
    from agentos.tools.builtin.session_search import create_session_search_tool
    from agentos.tools.registry import ToolRegistry

    registry = ToolRegistry()
    create_session_search_tool(storage, registry=registry)  # type: ignore[arg-type]
    registered = registry.get("session_search")
    assert registered is not None
    return json.loads(await _as(ctx, registered.handler, query="budget", **kwargs))


@pytest.mark.asyncio
async def test_session_search_returns_only_visible_hits(
    manager: _Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = _SearchStorage(manager)
    _configure(monkeypatch, visibility="agent")
    found = await _search(storage, _ctx())
    assert {r["session_key"] for r in found["results"]} == {
        OPS_MAIN,
        OPS_OTHER,
        OPS_CHILD,
        OPS_GRANDCHILD,
        OPS_CROSS_CHILD,
    }
    # Naming a hidden session finds nothing, like a missing one.
    hidden = await _search(storage, _ctx(), session_id=RESEARCH_MAIN)
    missing = await _search(storage, _ctx(), session_id="agent:research:does-not-exist")
    assert hidden == missing and hidden["results"] == []
    _configure(monkeypatch, visibility="tree")
    tree = await _search(storage, _ctx(), limit=2)
    assert len(tree["results"]) == 2
    assert {r["session_key"] for r in tree["results"]} <= {
        OPS_MAIN,
        OPS_CHILD,
        OPS_GRANDCHILD,
        OPS_CROSS_CHILD,
    }


@pytest.mark.asyncio
async def test_session_search_is_unchanged_for_defaults_and_operators(
    manager: _Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = _SearchStorage(manager)
    monkeypatch.setattr(sessions_tool, "_gateway_config", GatewayConfig())
    assert len((await _search(storage, _ctx()))["results"]) == len(ALL_KEYS)
    _configure(monkeypatch, visibility="self")
    assert len((await _search(storage, _ctx(CallerKind.WEB)))["results"]) == len(ALL_KEYS)
    # No over-fetch where nothing is filtered.
    assert storage.limits == [20, 20]


# ── acp ─────────────────────────────────────────────────────────────────────

OPS_ACP_OWN = "agent:ops:acp:own"
OPS_ACP_SIBLING = "agent:ops:acp:sibling"


@pytest.fixture
def acp_manager(manager: _Manager, monkeypatch: pytest.MonkeyPatch) -> _Manager:
    from agentos.tools.builtin import acp_tools

    for key, parent in ((OPS_ACP_OWN, OPS_MAIN), (OPS_ACP_SIBLING, OPS_OTHER)):
        manager.rows[key] = {**_row(key, "ops", parent), "origin": {"kind": "acp"}}
    live = [{"session_key": OPS_ACP_OWN}, {"session_key": OPS_ACP_SIBLING}]
    harness = SimpleNamespace(
        list_sessions=lambda: list(live), live_count=7, available=True, max_concurrent=8
    )
    monkeypatch.setattr(acp_tools, "_manager", lambda: harness)
    return manager


@pytest.mark.asyncio
@pytest.mark.parametrize("visibility", ["tree", "self"])
async def test_acp_controls_only_visible_harness_sessions(
    acp_manager: _Manager, monkeypatch: pytest.MonkeyPatch, visibility: str
) -> None:
    from agentos.tools.builtin import acp_tools

    _configure(monkeypatch, visibility=visibility)
    ctx = _ctx()
    row = await _as(ctx, acp_tools._authorized_session, OPS_ACP_OWN)
    assert row.session_key == OPS_ACP_OWN
    with pytest.raises(ToolError, match="Session not found"):
        await _as(ctx, acp_tools._authorized_session, OPS_ACP_SIBLING)
    payload = await _as(ctx, acp_tools._sessions_payload)
    assert [entry["session_key"] for entry in payload["live"]] == [OPS_ACP_OWN]
    assert payload["live_count"] == 1


@pytest.mark.asyncio
async def test_acp_is_unchanged_under_the_defaults(
    acp_manager: _Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.tools.builtin import acp_tools

    monkeypatch.setattr(sessions_tool, "_gateway_config", GatewayConfig())
    ctx = _ctx()
    assert (await _as(ctx, acp_tools._authorized_session, OPS_ACP_SIBLING)).session_key
    payload = await _as(ctx, acp_tools._sessions_payload)
    assert len(payload["live"]) == 2 and payload["live_count"] == 7


# ── a queued console turn: defaults unchanged, policy stricter ──────────────


def _queued_console_ctx() -> ToolContext:
    """A turn a Telegram sender queued on ops' web console session."""
    return ToolContext(
        session_key=OPS_MAIN,
        agent_id="ops",
        caller_kind=CallerKind.WEB,
        authority_ceiling=ToolAuthority(restricted=True, caller_kind="channel", agent_id="ops"),
    )


@pytest.mark.asyncio
async def test_default_config_queued_console_turn_sends_cross_agent_like_main(
    manager: _Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    # On main a WEB envelope returned before any cross-agent check, whatever
    # ceiling the queued turn carried. Under the defaults that is unchanged.
    monkeypatch.setattr(sessions_tool, "_gateway_config", GatewayConfig())
    await _as(_queued_console_ctx(), sessions_tool.sessions_send, RESEARCH_MAIN, "hi")
    assert manager.injected == [RESEARCH_MAIN]


@pytest.mark.asyncio
async def test_non_default_policy_refuses_the_same_queued_console_turn(
    manager: _Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    _configure(monkeypatch, visibility="all", allow_pairs=[["ops", "research"]])
    with pytest.raises(SafeToolError, match="allow_agents"):
        await _as(_queued_console_ctx(), sessions_tool.sessions_send, RESEARCH_MAIN, "hi")
    assert manager.injected == []


@pytest.mark.asyncio
async def test_listing_and_reading_agree_on_what_a_caller_spawned(
    manager: _Manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A row that only carries ``parent_session_key`` is not in the listed tree
    # (listing follows ``spawned_by``), so it is not readable through the tree
    # either; one with ``spawned_by`` is both.
    manager.rows["agent:research:subagent:legacy"] = {
        **_row("agent:research:subagent:legacy", "research"),
        "parent_session_key": OPS_MAIN,
    }
    _configure(monkeypatch, visibility="tree")
    ctx = _ctx()
    listed = await _listed(ctx)
    assert "agent:research:subagent:legacy" not in listed
    with pytest.raises(ToolError, match="Session not found"):
        await _history(ctx, "agent:research:subagent:legacy")
    assert OPS_CROSS_CHILD in listed
    assert (await _history(ctx, OPS_CROSS_CHILD))["session_key"] == OPS_CROSS_CHILD


@pytest.mark.asyncio
async def test_retired_search_scope_cannot_expand_to_all_sessions(manager: _Manager):
    storage = _SearchStorage(manager)
    with pytest.raises(ToolError, match="Unsupported search scope"):
        await _search(storage, _ctx(), scope="project")
    assert not storage.limits
