"""``sessions.list`` can narrow to one agent's sessions (``agentId``)."""

from __future__ import annotations

import pytest
import pytest_asyncio

from agentos.gateway.config import GatewayConfig
from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.gateway.rpc_sessions import _sessions_total, _with_pinned_sessions
from agentos.session.manager import SessionManager
from agentos.session.storage import SessionStorage


@pytest.fixture
def dispatcher():
    return get_dispatcher()


@pytest_asyncio.fixture
async def manager():
    storage = SessionStorage(":memory:")
    await storage.connect()
    mgr = SessionManager(storage, inject_time_prefix=False)
    yield mgr
    await storage.close()


@pytest.fixture
def ctx(manager) -> RpcContext:
    context = RpcContext(conn_id="test-conn", config=GatewayConfig())
    context.session_manager = manager
    return context


async def _seed(manager) -> None:
    """Interleaved: main m0 < alpha a0 < main m1 < alpha a1 < main m2 < alpha a2."""
    storage = manager._storage
    t = 1_000
    for i in range(3):
        for agent, tag in (("main", "m"), ("alpha", "a")):
            await manager.create(f"agent:{agent}:webchat:{tag}{i}", agent_id=agent)
            await storage.conn.execute(
                "UPDATE sessions SET updated_at = ? WHERE session_key = ?",
                (t, f"agent:{agent}:webchat:{tag}{i}"),
            )
            t += 1
    await storage.conn.commit()


def _keys(res) -> list[str]:
    return [row["key"] for row in res.payload["sessions"]]


@pytest.mark.asyncio
async def test_agent_filter_returns_only_that_agent_newest_first(dispatcher, ctx, manager):
    # A1
    await _seed(manager)
    res = await dispatcher.dispatch("r1", "sessions.list", {"agentId": "alpha"}, ctx)
    assert res.ok is True
    assert _keys(res) == [
        "agent:alpha:webchat:a2",
        "agent:alpha:webchat:a1",
        "agent:alpha:webchat:a0",
    ]
    assert {row["agentId"] for row in res.payload["sessions"]} == {"alpha"}
    assert res.payload["count"] == res.payload["total"] == 3


@pytest.mark.asyncio
async def test_agent_filter_runs_before_limit_and_total_is_filtered(dispatcher, ctx, manager):
    # A1: limit 2 of 6 rows would hold only 1 alpha row if the filter ran after it.
    await _seed(manager)
    res = await dispatcher.dispatch("r1", "sessions.list", {"agentId": "alpha", "limit": 2}, ctx)
    assert _keys(res) == ["agent:alpha:webchat:a2", "agent:alpha:webchat:a1"]
    assert res.payload["count"] == 2
    assert res.payload["total"] == 3  # alpha only, not all 6


@pytest.mark.asyncio
async def test_snake_case_alias_and_normalized_id(dispatcher, ctx, manager):
    await _seed(manager)
    snake = await dispatcher.dispatch("r1", "sessions.list", {"agent_id": "alpha"}, ctx)
    assert len(snake.payload["sessions"]) == 3
    # ``default`` is the storage alias for ``main``; case/whitespace are normalized.
    alias = await dispatcher.dispatch("r2", "sessions.list", {"agentId": " Default "}, ctx)
    assert {row["agentId"] for row in alias.payload["sessions"]} == {"main"}
    assert len(alias.payload["sessions"]) == 3


@pytest.mark.asyncio
async def test_unknown_agent_is_an_empty_page(dispatcher, ctx, manager):
    await _seed(manager)
    res = await dispatcher.dispatch("r1", "sessions.list", {"agentId": "ghost"}, ctx)
    assert res.ok is True
    assert res.payload["sessions"] == []
    assert res.payload["count"] == res.payload["total"] == 0


@pytest.mark.asyncio
async def test_absent_param_is_unchanged(dispatcher, ctx, manager):
    # A2: no filter -> every agent's rows, same fields, same total as before.
    await _seed(manager)
    res = await dispatcher.dispatch("r1", "sessions.list", {"limit": 4}, ctx)
    assert _keys(res) == [
        "agent:alpha:webchat:a2",
        "agent:main:webchat:m2",
        "agent:alpha:webchat:a1",
        "agent:main:webchat:m1",
    ]
    assert res.payload["count"] == 4
    assert res.payload["total"] == 6
    empty = await dispatcher.dispatch("r2", "sessions.list", {}, ctx)
    assert len(empty.payload["sessions"]) == 6
    # A null filter is "not given", never a wider-or-narrower surprise.
    null = await dispatcher.dispatch("r3", "sessions.list", {"agentId": None}, ctx)
    assert _keys(null) == _keys(empty)
    # The filter only narrows: each row is identical to its unfiltered twin.
    filtered = await dispatcher.dispatch("r4", "sessions.list", {"agentId": "alpha"}, ctx)
    by_key = {row["key"]: row for row in empty.payload["sessions"]}
    for row in filtered.payload["sessions"]:
        assert row == by_key[row["key"]]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad", [123, True, ["alpha"], {"id": "alpha"}, "", "   ", "!!!", "---", " . "]
)
@pytest.mark.parametrize("name", ["agentId", "agent_id"])
async def test_bad_agent_id_is_rejected(dispatcher, ctx, manager, name, bad):
    # A3
    await _seed(manager)
    res = await dispatcher.dispatch("r1", "sessions.list", {name: bad}, ctx)
    assert res.ok is False
    assert res.error.code == "INVALID_REQUEST"
    # The other name being fine does not hide it.
    other = "agent_id" if name == "agentId" else "agentId"
    res = await dispatcher.dispatch("r2", "sessions.list", {name: bad, other: "main"}, ctx)
    assert res.ok is False
    assert res.error.code == "INVALID_REQUEST"


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["main", " Main ", "default", " DEFAULT "])
@pytest.mark.parametrize("name", ["agentId", "agent_id"])
async def test_every_spelling_of_main_lists_only_main(dispatcher, ctx, manager, name, value):
    await _seed(manager)
    res = await dispatcher.dispatch("r1", "sessions.list", {name: value}, ctx)
    assert res.ok is True
    assert {row["agentId"] for row in res.payload["sessions"]} == {"main"}
    assert res.payload["count"] == res.payload["total"] == 3


@pytest.mark.asyncio
async def test_an_id_that_only_needs_normalizing_is_kept(dispatcher, ctx, manager):
    await manager.create("agent:my-agent:webchat:x", agent_id="my-agent")
    for value in ("my-agent", "My Agent", "my.agent!"):
        res = await dispatcher.dispatch("r1", "sessions.list", {"agentId": value}, ctx)
        assert _keys(res) == ["agent:my-agent:webchat:x"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("camel", "snake", "agent"),
    [
        ("alpha", " Alpha ", "alpha"),
        ("main", "default", "main"),
        ("alpha", None, "alpha"),
        (None, "alpha", "alpha"),
    ],
)
async def test_both_names_for_one_agent_are_accepted(dispatcher, ctx, manager, camel, snake, agent):
    await _seed(manager)
    params = {"agentId": camel, "agent_id": snake}
    res = await dispatcher.dispatch("r1", "sessions.list", params, ctx)
    assert res.ok is True
    assert {row["agentId"] for row in res.payload["sessions"]} == {agent}


@pytest.mark.asyncio
@pytest.mark.parametrize(("camel", "snake"), [("alpha", "main"), ("default", "alpha")])
async def test_names_for_different_agents_are_rejected(dispatcher, ctx, manager, camel, snake):
    await _seed(manager)
    params = {"agentId": camel, "agent_id": snake}
    res = await dispatcher.dispatch("r1", "sessions.list", params, ctx)
    assert res.ok is False
    assert res.error.code == "INVALID_REQUEST"


@pytest.mark.asyncio
async def test_include_pinned_with_filter_adds_only_that_agents_pins(dispatcher, ctx, manager):
    await _seed(manager)
    for key in ("agent:alpha:webchat:a0", "agent:main:webchat:m0"):
        await manager._storage.set_session_pinned_at(key, 5)
    res = await dispatcher.dispatch(
        "r1", "sessions.list", {"agentId": "alpha", "limit": 1, "includePinned": True}, ctx
    )
    # newest alpha row + alpha's older pin; main's pin stays out.
    assert _keys(res) == ["agent:alpha:webchat:a2", "agent:alpha:webchat:a0"]
    unfiltered = await dispatcher.dispatch(
        "r2", "sessions.list", {"limit": 1, "includePinned": True}, ctx
    )
    assert "agent:main:webchat:m0" in _keys(unfiltered)


@pytest.mark.asyncio
async def test_storage_count_and_pins_take_an_agent(manager):
    await _seed(manager)
    storage = manager._storage
    assert await storage.count_sessions() == 6
    assert await storage.count_sessions(agent_id="alpha") == 3
    assert await storage.count_sessions(agent_id="default") == 3
    await storage.set_session_pinned_at("agent:alpha:webchat:a1", 5)
    await storage.set_session_pinned_at("agent:main:webchat:m1", 5)
    assert len(await storage.list_pinned_sessions()) == 2
    pinned = await storage.list_pinned_sessions(agent_id="alpha")
    assert [s.session_key for s in pinned] == ["agent:alpha:webchat:a1"]


@pytest.mark.asyncio
async def test_legacy_storage_without_agent_aware_helpers_does_not_widen():
    class Node:
        def __init__(self, key: str, agent: str) -> None:
            self.session_key = key
            self.agent_id = agent

    class Legacy:
        async def list_pinned_sessions(self):
            return [Node("agent:main:x:1", "main"), Node("agent:alpha:x:2", "alpha")]

        async def count_sessions(self):
            return 9

    # A double that ignores the filter must not add other agents' pins.
    class LegacyKw(Legacy):
        async def list_pinned_sessions(self, agent_id=None):
            return await super().list_pinned_sessions()

    got = await _with_pinned_sessions(LegacyKw(), [], "alpha")
    assert [s.session_key for s in got] == ["agent:alpha:x:2"]
    # A counter that cannot take the filter falls back to the page size, not the global count.
    assert await _sessions_total(Legacy(), 2, 2, "alpha") == 2
    # Unfiltered behaviour is untouched.
    assert await _sessions_total(Legacy(), 2, 2) == 9
