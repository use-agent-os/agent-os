"""``sessions.children`` and ``parent_session_key`` on a child's ``sessions.changed``."""

from __future__ import annotations

from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.gateway.access import ConnectionSurface
from agentos.gateway.auth import AccessContext
from agentos.gateway.boot import _make_task_session_lifecycle_listener
from agentos.gateway.config import GatewayConfig
from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.gateway.rpc.registry import RpcHandlerError
from agentos.gateway.rpc_session_children import (
    LABEL_CHARS,
    MAX_LIMIT,
    _handle_sessions_children,
    child_label,
)
from agentos.gateway.session_lifecycle import TaskLifecycleEvent
from agentos.session.manager import SessionManager
from agentos.session.models import AgentTaskRecord, AgentTaskStatus, SessionNode
from agentos.session.storage import SessionStorage

PARENT = "agent:main:webchat:parent"
EXECUTION_PROMPT = "You are a subagent. SYSTEM PROMPT THAT MUST NEVER LEAK"


@pytest.fixture
async def store() -> AsyncIterator[SessionStorage]:
    storage = SessionStorage(":memory:")
    await storage.connect()
    try:
        yield storage
    finally:
        await storage.close()


def _ctx(mgr: Any, surface: ConnectionSurface = ConnectionSurface.CONTROL) -> RpcContext:
    access = AccessContext(surface=surface, admitted=True, credential_verified=False)
    return RpcContext(conn_id="c", access=access, config=GatewayConfig(), session_manager=mgr)


async def _children(mgr: Any, **params: Any) -> dict[str, Any]:
    res = await get_dispatcher().dispatch(
        "1", "sessions.children", {"key": PARENT, **params}, _ctx(mgr)
    )
    assert res.ok, res.error
    return res.payload


def _child(n: int, *, created_at: int, parent: str = PARENT, **fields: Any) -> SessionNode:
    return SessionNode(
        session_key=f"agent:main:subagent:{n:04d}",
        agent_id="main",
        created_at=created_at,
        updated_at=created_at,
        spawned_by=parent,
        parent_session_key=parent,
        spawn_depth=1,
        origin={
            "kind": "subagent",
            "parent_session_key": parent,
            "parent_task_id": "ptask",
            "task": fields.pop("task", f"Task number {n}\nsecond line"),
            "execution_task": EXECUTION_PROMPT,
        },
        **fields,
    )


async def _task(
    store: SessionStorage, key: str, status: AgentTaskStatus, *, created: int, **times: Any
) -> None:
    await store.create_agent_task(
        AgentTaskRecord(
            session_key=key,
            status=status,
            run_kind="subagent",
            created_at=created,
            updated_at=created,
            **times,
        )
    )


async def _parent(store: SessionStorage) -> SessionManager:
    mgr = SessionManager(store, inject_time_prefix=False)
    await mgr.create(PARENT, agent_id="main")
    return mgr


async def test_rows_in_spawn_order_with_label_status_times_model_usage(
    store: SessionStorage,
) -> None:
    mgr = await _parent(store)
    long_task = "Investigate " + "the flaky build " * 20
    rows = [
        _child(1, created_at=1_000, display_name="  Named   child ", model="anthropic/x"),
        _child(2, created_at=2_000, task=f"\n\n  {long_task}\nmore"),
        _child(3, created_at=3_000, input_tokens=120, output_tokens=30, total_cost_usd=0.25),
        _child(4, created_at=4_000),
        _child(5, created_at=5_000),
        _child(6, created_at=6_000, status="killed", ended_at=6_500),
    ]
    # Insert out of order and touch updated_at: neither may move the order.
    for node in reversed(rows):
        node.updated_at = 10_000 - node.created_at
        await store.upsert_session(node)
    await store.upsert_session(_child(99, created_at=500, parent="agent:main:webchat:other"))
    k = [r.session_key for r in rows]
    await _task(
        store, k[0], AgentTaskStatus.SUCCEEDED, created=1_001, started_at=1_010, finished_at=1_900
    )
    await _task(store, k[1], AgentTaskStatus.RUNNING, created=2_001, started_at=2_050)
    await _task(
        store, k[2], AgentTaskStatus.FAILED, created=3_001, started_at=3_010, finished_at=3_500
    )
    await _task(store, k[3], AgentTaskStatus.QUEUED, created=4_001)
    await _task(
        store, k[4], AgentTaskStatus.TIMEOUT, created=5_001, started_at=5_010, finished_at=5_900
    )
    # Child 1 got a follow-up turn that was cancelled: status and ended_at
    # follow the latest turn, started_at stays at the child's first start.
    await _task(
        store, k[0], AgentTaskStatus.CANCELLED, created=1_950, started_at=1_960, finished_at=1_970
    )

    payload = await _children(mgr)

    assert payload["key"] == PARENT
    assert [c["key"] for c in payload["children"]] == k
    assert (payload["count"], payload["total"], payload["has_more"]) == (6, 6, False)
    by_key = {c["key"]: c for c in payload["children"]}
    first, second, third, fourth, fifth, sixth = (by_key[x] for x in k)

    assert (first["label"], first["label_source"]) == ("Named child", "name")
    assert first["status"] == "cancelled" and first["task_status"] == "cancelled"
    assert (first["started_at"], first["ended_at"]) == (1_010, 1_970)
    assert first["model"] == "anthropic/x" and first["usage"] is None

    assert second["label_source"] == "task" and len(second["label"]) == LABEL_CHARS
    assert second["label"].startswith("Investigate the flaky build") and second["label"].endswith(
        "…"
    )
    assert (second["status"], second["started_at"], second["ended_at"]) == ("running", 2_050, None)

    assert (third["status"], third["ended_at"]) == ("failed", 3_500)
    assert third["usage"] == {
        "input_tokens": 120,
        "output_tokens": 30,
        "total_tokens": 150,
        "cost_usd": 0.25,
    }
    assert (fourth["status"], fourth["started_at"], fourth["ended_at"]) == ("queued", None, None)
    assert (fifth["status"], fifth["task_status"]) == ("failed", "timeout")
    assert (sixth["status"], sixth["task_id"], sixth["ended_at"]) == ("cancelled", None, 6_500)

    for row in payload["children"]:
        assert row["agent_id"] == "main" and row["runtime"] == "subagent"
        assert row["spawn_depth"] == 1 and row["parent_task_id"] == "ptask"
        assert row["lifecycle"] == "open"
        assert EXECUTION_PROMPT not in repr(row) and "origin" not in row
        assert row["label"] == row["label"].strip() and "\n" not in row["label"]


async def test_more_children_than_the_sessions_list_cap(store: SessionStorage) -> None:
    mgr = await _parent(store)
    total = 520
    for n in range(total):
        await store.upsert_session(_child(n, created_at=1_000 + n))
    # 500 newer, unrelated sessions push every child off sessions.list's page.
    for n in range(500):
        await store.upsert_session(
            SessionNode(
                session_key=f"agent:main:webchat:x{n}", created_at=10**9 + n, updated_at=10**9 + n
            )
        )
    listed = await get_dispatcher().dispatch("1", "sessions.list", {"limit": 500}, _ctx(mgr))
    assert not any(":subagent:" in row["key"] for row in listed.payload["sessions"])

    seen: list[str] = []
    offset = 0
    while True:
        page = await _children(mgr, limit=MAX_LIMIT, offset=offset)
        assert page["total"] == total and page["offset"] == offset
        seen += [c["key"] for c in page["children"]]
        if not page["has_more"]:
            break
        offset += page["count"]
    assert seen == [f"agent:main:subagent:{n:04d}" for n in range(total)]
    assert (await _children(mgr, limit=10_000))["count"] == MAX_LIMIT  # clamped


async def test_default_limit_and_parameter_validation(store: SessionStorage) -> None:
    mgr = await _parent(store)
    for n in range(3):
        await store.upsert_session(_child(n, created_at=1_000 + n))
    assert (await _children(mgr))["count"] == 3
    page = await _children(mgr, limit=2, offset=1)
    assert [c["key"][-4:] for c in page["children"]] == ["0001", "0002"]
    dispatcher = get_dispatcher()
    for params in (
        {"key": PARENT, "limit": 0},
        {"key": PARENT, "limit": True},
        {"key": PARENT, "offset": -1},
        {"key": PARENT, "offset": "1"},
        {},
    ):
        res = await dispatcher.dispatch("1", "sessions.children", params, _ctx(mgr))
        assert not res.ok and res.error.code == "INVALID_REQUEST", params


async def test_unknown_parent_is_not_found_and_childless_parent_is_empty(
    store: SessionStorage,
) -> None:
    mgr = await _parent(store)
    assert (await _children(mgr))["children"] == []
    res = await get_dispatcher().dispatch(
        "1", "sessions.children", {"key": "agent:main:webchat:none"}, _ctx(mgr)
    )
    assert not res.ok and res.error.code == "NOT_FOUND"
    assert res.error.details == {"code": "session.not_found"}


async def test_channel_and_node_callers_are_refused(store: SessionStorage) -> None:
    mgr = await _parent(store)
    entry = get_dispatcher().get_entry("sessions.children")
    assert entry is not None and entry.audiences == frozenset({ConnectionSurface.CONTROL})
    for surface in (ConnectionSurface.CHANNEL, ConnectionSurface.NODE):
        res = await get_dispatcher().dispatch(
            "1", "sessions.children", {"key": PARENT}, _ctx(mgr, surface)
        )
        assert not res.ok and res.error.code == "UNAUTHORIZED"
    with pytest.raises(RpcHandlerError) as caught:
        await _handle_sessions_children({"key": PARENT}, _ctx(mgr, ConnectionSurface.CHANNEL))
    assert caught.value.code == "FORBIDDEN"


async def test_storage_without_the_ordered_query_still_answers_in_spawn_order() -> None:
    rows = [_child(n, created_at=c) for n, c in ((1, 300), (2, 100), (3, 200))]

    class _Storage:
        async def get_session(self, key: str) -> Any:
            return SimpleNamespace(session_key=key) if key == PARENT else None

        async def list_sessions(self, *, spawned_by: str, limit: int, offset: int) -> list:
            assert spawned_by == PARENT
            return rows[offset : offset + limit]

    mgr = SimpleNamespace(storage=_Storage())
    payload = await _children(mgr)
    assert [c["key"][-4:] for c in payload["children"]] == ["0002", "0003", "0001"]
    assert payload["total"] == 3 and all(c["status"] == "running" for c in payload["children"])


def test_label_falls_back_to_the_acp_label_then_the_key() -> None:
    acp = SimpleNamespace(
        session_key="agent:main:acp:ab12",
        display_name=None,
        origin={"kind": "acp"},
        label="acp:harness-a",
    )
    bare = SimpleNamespace(
        session_key="agent:main:subagent:cd34", display_name="", origin=None, label=None
    )
    assert child_label(acp) == ("acp:harness-a", "label")
    assert child_label(bare) == ("cd34", "key")


# -- sessions.changed -------------------------------------------------------------


def _event(phase: str, status: AgentTaskStatus, run_kind: str = "subagent") -> TaskLifecycleEvent:
    return TaskLifecycleEvent(
        phase=phase,  # type: ignore[arg-type]
        session_key="agent:main:subagent:0001",
        task_id="t1",
        task_status=status,
        run_kind=run_kind,
    )


@pytest.mark.parametrize("run_kind", ["subagent", "acp"])
async def test_child_sessions_changed_carries_parent_session_key(
    store: SessionStorage, run_kind: str
) -> None:
    mgr = await _parent(store)
    await store.upsert_session(_child(1, created_at=1_000))
    sent: list[tuple[str, str, dict[str, Any]]] = []

    async def _emit(key: str, event: str, payload: dict[str, Any]) -> None:
        sent.append((key, event, payload))

    listener = _make_task_session_lifecycle_listener(session_manager=mgr, event_emitter=_emit)
    await listener(_event("running", AgentTaskStatus.RUNNING, run_kind))
    await listener(_event("terminal", AgentTaskStatus.SUCCEEDED, run_kind))

    assert [(k, e) for k, e, _ in sent] == [("agent:main:subagent:0001", "sessions.changed")] * 2
    running, terminal = (p for _, _, p in sent)
    assert running["parent_session_key"] == terminal["parent_session_key"] == PARENT
    # Additive: the fields the event already had are unchanged.
    assert running["reason"] == "task_running" and running["run_kind"] == run_kind
    assert running["active_task"]["status"] == "running"
    assert terminal["reason"] == "task_terminal" and terminal["last_task"]["task_id"] == "t1"


async def test_child_event_without_a_known_parent_omits_the_field() -> None:
    sent: list[dict[str, Any]] = []

    async def _emit(_key: str, _event_name: str, payload: dict[str, Any]) -> None:
        sent.append(payload)

    class _Broken:
        async def get_session(self, _key: str) -> Any:
            raise RuntimeError("db gone")

    for manager in (SimpleNamespace(), _Broken()):
        listener = _make_task_session_lifecycle_listener(
            session_manager=manager, event_emitter=_emit
        )
        await listener(_event("running", AgentTaskStatus.RUNNING))
    assert len(sent) == 2
    assert all("parent_session_key" not in p and p["reason"] == "task_running" for p in sent)


# -- review round 1 -----------------------------------------------------------------


def test_sessions_children_is_registered_control_only() -> None:
    entry = get_dispatcher().get_entry("sessions.children")
    assert entry is not None and entry.audiences == frozenset({ConnectionSurface.CONTROL})


def _agent_children_ctx(mgr: Any, bound: str | None) -> RpcContext:
    from agentos.gateway.agent_surface import AgentBinding

    access = AccessContext(
        surface=ConnectionSurface.CONTROL,
        admitted=True,
        credential_verified=False,
        agent=AgentBinding(via="window", session_key=bound),
    )
    return RpcContext(conn_id="c", access=access, config=GatewayConfig(), session_manager=mgr)


async def test_agent_callers_list_only_their_own_children(store: SessionStorage) -> None:
    mgr = await _parent(store)
    await store.upsert_session(_child(1, created_at=1_000))
    own = await get_dispatcher().dispatch(
        "1", "sessions.children", {"key": PARENT}, _agent_children_ctx(mgr, PARENT)
    )
    assert own.ok and own.payload["total"] == 1
    for bound in ("agent:main:subagent:0001", "agent:main:webchat:other", None):
        res = await get_dispatcher().dispatch(
            "1", "sessions.children", {"key": PARENT}, _agent_children_ctx(mgr, bound)
        )
        assert not res.ok and res.error.code == "FORBIDDEN", bound
        assert res.error.details["reason"] == "agent_scope"


@pytest.mark.parametrize("visibility", ["all", "agent", "tree", "self"])
async def test_own_session_children_are_listed_under_every_session_visibility(
    store: SessionStorage, visibility: str
) -> None:
    from agentos.gateway.config import SessionAccessConfig

    mgr = await _parent(store)
    await store.upsert_session(_child(1, created_at=1_000))
    await store.upsert_session(_child(2, created_at=2_000, parent="agent:main:subagent:0001"))
    config = GatewayConfig(session_access=SessionAccessConfig(visibility=visibility))

    def _with(ctx: RpcContext) -> RpcContext:
        ctx.config = config
        return ctx

    dispatcher = get_dispatcher()
    # Its own session's children: every mode, "self" included. Listing them is
    # a read of its own session, which [session_access] does not restrict.
    own = await dispatcher.dispatch(
        "1", "sessions.children", {"key": PARENT}, _with(_agent_children_ctx(mgr, PARENT))
    )
    assert own.ok and own.payload["total"] == 1, (visibility, own.error)
    # A child's children (or anyone else's): never.
    res = await dispatcher.dispatch(
        "1",
        "sessions.children",
        {"key": "agent:main:subagent:0001"},
        _with(_agent_children_ctx(mgr, PARENT)),
    )
    assert not res.ok and res.error.code == "FORBIDDEN", visibility
    assert res.error.details["reason"] == "agent_scope"
    # The gateway owner's console: any session.
    res = await dispatcher.dispatch(
        "1", "sessions.children", {"key": "agent:main:subagent:0001"}, _with(_ctx(mgr))
    )
    assert res.ok and res.payload["total"] == 1, (visibility, res.error)


async def test_started_at_is_the_first_start_over_every_task_row(store: SessionStorage) -> None:
    mgr = await _parent(store)
    node = _child(1, created_at=1_000)
    await store.upsert_session(node)
    # The first turn started earliest; 120 later turns push it out of the
    # newest-100 rows the status is read from.
    await _task(
        store,
        node.session_key,
        AgentTaskStatus.SUCCEEDED,
        created=1_001,
        started_at=1_002,
        finished_at=1_003,
    )
    for n in range(120):
        t = 2_000 + n * 10
        await _task(
            store,
            node.session_key,
            AgentTaskStatus.SUCCEEDED,
            created=t,
            started_at=t + 1,
            finished_at=t + 5,
        )
    [row] = (await _children(mgr))["children"]
    assert row["status"] == "done" and row["started_at"] == 1_002
    assert row["ended_at"] == 2_000 + 119 * 10 + 5
    assert row["duration_ms"] == row["ended_at"] - row["started_at"]


def test_unknown_statuses_are_failed_not_running() -> None:
    from agentos.gateway.rpc_session_children import _child_state

    weird = SimpleNamespace(
        status="paused-by-future-writer", task_id="t9", started_at=10, finished_at=None
    )
    state = _child_state(SimpleNamespace(status="running"), [weird])
    assert state["status"] == "failed" and state["task_status"] == "paused-by-future-writer"
    bare = _child_state(SimpleNamespace(status="hibernating", started_at=None), [])
    assert bare["status"] == "failed" and bare["task_status"] == "hibernating"
    known = _child_state(SimpleNamespace(status="killed", started_at=1, ended_at=2), [])
    assert known["status"] == "cancelled" and known["task_status"] is None


async def test_agent_name_and_duration(store: SessionStorage) -> None:
    from agentos.agents.registry import AgentRegistry
    from agentos.gateway.config import AgentEntryConfig

    mgr = await _parent(store)
    config = GatewayConfig(agents=[AgentEntryConfig(id="researcher", name="Researcher")])
    done = _child(1, created_at=1_000)
    running = _child(2, created_at=2_000)
    queued = _child(3, created_at=3_000)
    done.agent_id = "researcher"
    for node in (done, running, queued):
        await store.upsert_session(node)
    await _task(
        store,
        done.session_key,
        AgentTaskStatus.SUCCEEDED,
        created=1_001,
        started_at=1_100,
        finished_at=1_600,
    )
    await _task(
        store, running.session_key, AgentTaskStatus.RUNNING, created=2_001, started_at=2_100
    )
    await _task(store, queued.session_key, AgentTaskStatus.QUEUED, created=3_001)
    ctx = _ctx(mgr)
    ctx.agent_registry = AgentRegistry(config, persist_changes=False)
    res = await get_dispatcher().dispatch("1", "sessions.children", {"key": PARENT}, ctx)
    assert res.ok, res.error
    rows = {r["key"][-4:]: r for r in res.payload["children"]}
    assert rows["0001"]["agent_name"] == "Researcher"
    assert rows["0002"]["agent_name"] == "Main Agent"
    assert rows["0001"]["duration_ms"] == 500
    assert rows["0002"]["duration_ms"] == res.payload["ts"] - 2_100
    assert rows["0003"]["duration_ms"] is None
    # Without a registry the field is there and null.
    assert (await _children(mgr))["children"][0]["agent_name"] is None
