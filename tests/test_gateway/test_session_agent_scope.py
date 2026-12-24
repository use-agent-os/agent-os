"""Which sessions an agent's connection reaches over RPC (``gateway.session_read_access``).

Every call goes through the real dispatcher, over a connection whose binding
``AgentSurface.attach`` derived from what it presented: an agent token, a
process the gateway spawned, an open exec window, or the owner's proofs (none
on loopback, a paired device, a browser passkey session, the desktop's secret,
the gateway token from another machine). An agent's connection reaches its own
session and the sessions it spawned; anything else is ``FORBIDDEN``, and every
list, subscription and replay holds the same line. The owner's connections are
not narrowed.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import replace
from types import SimpleNamespace
from typing import Any

import pytest

from agentos import run_kinds
from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import AgentBinding, AgentSurface
from agentos.gateway.auth import AccessContext
from agentos.gateway.config import GatewayConfig, SessionAccessConfig
from agentos.gateway.routing import RouteEnvelope, SourceKind
from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.gateway.task_runtime import TaskRuntime
from agentos.gateway.websocket import SubscriptionManager
from agentos.session.manager import SessionManager
from agentos.session.storage import SessionStorage

OWN = "agent:coder:webchat:own"
CHILD = "agent:coder:subagent:kid"
GRANDCHILD = "agent:coder:subagent:grandkid"
# A child from before ``spawned_by``: linked only by ``parent_session_key``.
LEGACY_CHILD = "agent:coder:subagent:oldkid"
OTHER = "agent:main:webchat:other"
OTHER_TITLE = "the other session's title"
OTHER_TEXT = "a line only the other session holds"

#: The binding that names a session: a token this gateway minted for ``OWN``.
SESSION_BINDINGS = ("token",)
#: Recognized as an agent's but naming no session, bound while an exec window
#: is open in ``OTHER`` (another chat runs a command): a gateway-spawned
#: process, a connection that proves nothing, a token this gateway never minted.
SESSIONLESS_BINDINGS = ("process", "window", "stale_token")
AGENT_BINDINGS = SESSION_BINDINGS + SESSIONLESS_BINDINGS
OWN_SESSIONS = {OWN, CHILD, LEGACY_CHILD}
OWNER_BINDINGS = ("unbound", "device", "device_session", "desktop", "remote")
SCOPE_CODES = {"session.read_forbidden", "session.write_forbidden"}

# method -> (params for a target key, write?)
KEYED: dict[str, tuple[Callable[[str], dict[str, Any]], bool]] = {
    # reads
    "sessions.get": (lambda k: {"key": k}, False),
    "sessions.resolve": (lambda k: {"key": k}, False),
    "sessions.messages.subscribe": (lambda k: {"key": k}, False),
    "chat.history": (lambda k: {"sessionKey": k}, False),
    "chat.entry": (lambda k: {"sessionKey": k, "entryId": "e-1"}, False),
    "chat.thinking": (lambda k: {"sessionKey": k, "messageId": "m-1"}, False),
    "chat.suggestNext": (lambda k: {"sessionKey": k}, False),
    "goal.get": (lambda k: {"key": k}, False),
    "router.hold.get": (lambda k: {"key": k}, False),
    "acp.status": (lambda k: {"session_key": k}, False),
    "usage.status": (lambda k: {"sessionKey": k}, False),
    "artifacts.download": (lambda k: {"session_key": k, "artifact_id": "a-1"}, False),
    "checkpoints.rollback": (lambda k: {"key": k, "args": "list"}, False),
    # stops and changes
    "sessions.abort": (lambda k: {"key": k}, True),
    "sessions.patch": (lambda k: {"key": k}, True),
    "sessions.rename": (lambda k: {"key": k, "name": "renamed"}, True),
    "sessions.pin": (lambda k: {"key": k, "pinned": True}, True),
    "sessions.reset": (lambda k: {"key": k}, True),
    "sessions.delete": (lambda k: {"key": k}, True),
    "sessions.contextCompact": (lambda k: {"key": k}, True),
    "sessions.compact": (lambda k: {"key": k}, True),
    "sessions.truncate": (lambda k: {"key": k, "maxMessages": 5}, True),
    "chat.abort": (lambda k: {"sessionKey": k}, True),
    "chat.inject": (lambda k: {"sessionKey": k, "role": "user", "content": "x"}, True),
    "goal.command": (lambda k: {"key": k, "args": ""}, True),
    "router.hold.set": (lambda k: {"key": k, "tier": "default"}, True),
    "router.hold.clear": (lambda k: {"key": k}, True),
    "acp.cancel": (lambda k: {"session_key": k}, True),
    "acp.close": (lambda k: {"session_key": k}, True),
}


class _Conn:
    """A connection that records the events it is sent."""

    def __init__(self) -> None:
        self.events: list[tuple[str, Any]] = []

    async def send_event(self, event: str, payload: Any = None, **_: Any) -> None:
        self.events.append((event, payload))


@pytest.fixture
def devices(monkeypatch: pytest.MonkeyPatch) -> None:
    """The paired device the device bindings proved still stands."""
    from agentos.gateway import agent_surface
    from agentos.gateway.devices import get_device_registry

    # On the registry itself, not its getter: a handler module first imported
    # under a replaced getter would keep the stand-in for the rest of the run.
    monkeypatch.setattr(
        get_device_registry(), "standing", lambda device_id: "verified" if device_id else None
    )

    # The remote binding's peer is another machine, whatever the CI host holds.
    monkeypatch.setattr(agent_surface, "is_own_address", lambda addr: False)


@pytest.fixture(autouse=True)
def no_model_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    """``chat.suggestNext`` answers from a stub, never a provider."""

    async def _suggest(session_key: str) -> None:
        return None

    monkeypatch.setattr(
        "agentos.gateway.session_suggester.suggester_for",
        lambda *a, **k: SimpleNamespace(suggest=_suggest),
    )


@pytest.fixture
async def store() -> AsyncIterator[SessionStorage]:
    storage = SessionStorage(":memory:")
    await storage.connect()
    yield storage
    await storage.close()


@pytest.fixture
async def manager(store: SessionStorage) -> SessionManager:
    mgr = SessionManager(store, inject_time_prefix=False)
    await mgr.create(OWN, agent_id="coder")
    await mgr.create(CHILD, agent_id="coder", spawned_by=OWN)
    await mgr.create(GRANDCHILD, agent_id="coder", spawned_by=CHILD)
    await mgr.create(LEGACY_CHILD, agent_id="coder", parent_session_key=OWN)
    await mgr.create(
        OTHER, agent_id="main", display_name=OTHER_TITLE, total_tokens=999, total_cost_usd=1.5
    )
    await mgr.append_message(OTHER, role="user", content=OTHER_TEXT)
    return mgr


def _access(*, verified: bool = False) -> AccessContext:
    return AccessContext(
        surface=ConnectionSurface.CONTROL, admitted=True, credential_verified=verified
    )


def bound_access(kind: str) -> AccessContext:
    """The access ``AgentSurface.attach`` gives a connection of *kind*.

    ``token`` is the agent's own CLI, bound to ``OWN``. The sessionless kinds
    connect while one exec window is open, in ``OTHER``'s chat.
    """
    surface = AgentSurface()
    if kind == "token":
        token = surface.mint_token(OWN, "coder")
        access = surface.attach(_access(), {"agentToken": token})
    elif kind == "process":
        with surface.exec_window(OTHER):
            access = surface.attach(_access(), {}, agent_process=True)
    elif kind == "window":
        with surface.exec_window(OTHER):
            access = surface.attach(_access(), {})
    elif kind == "stale_token":
        with surface.exec_window(OTHER):
            access = surface.attach(_access(), {"agentToken": "x" * 43})
    elif kind == "unbound":
        access = surface.attach(_access(), {})
    elif kind in ("device", "device_session"):
        paired = SimpleNamespace(
            device_id="dev-1", key_format="p256-raw" if kind == "device" else "webauthn"
        )
        access = surface.attach(
            _access(),
            {},
            device=(paired, "verified"),
            device_signed=kind == "device",
            device_session=None if kind == "device" else "digest",
        )
    elif kind == "desktop":
        surface.set_operator_secret("spawn-secret")
        access = surface.attach(_access(), {"operatorSecret": "spawn-secret"})
    elif kind == "remote":
        access = surface.attach(_access(verified=True), {}, peer_ip="203.0.113.7")
    else:  # pragma: no cover - a typo in a parameter list
        raise AssertionError(kind)
    if kind in AGENT_BINDINGS:
        assert access.agent is not None and access.agent.recognized, kind
        # Only a minted token names a session; never the open window's.
        assert access.agent.session_key == (OWN if kind == "token" else None), kind
    elif kind == "unbound":
        assert access.agent == AgentBinding(via="unbound")
    else:
        assert access.agent is None and access.operator_via == kind, (kind, access)
    return access


def make_ctx(
    kind: str,
    manager: SessionManager,
    *,
    config: GatewayConfig | None = None,
    subs: SubscriptionManager | None = None,
    task_runtime: Any = None,
    conn_id: str = "c-1",
) -> RpcContext:
    return RpcContext(
        conn_id=conn_id,
        access=bound_access(kind),
        config=config or GatewayConfig(),
        session_manager=manager,
        subscription_manager=subs,
        task_runtime=task_runtime,
    )


async def call(method: str, params: dict[str, Any], ctx: RpcContext) -> Any:
    return await get_dispatcher().dispatch("r1", method, params, ctx)


def scope_refusal(res: Any) -> dict[str, Any] | None:
    """The details of a session-scope refusal, or ``None`` for any other answer."""
    if res.ok or res.error is None or res.error.code != "FORBIDDEN":
        return None
    details = res.error.details or {}
    return details if details.get("code") in SCOPE_CODES else None


# ── The route table ──────────────────────────────────────────────────────────


@pytest.mark.usefixtures("devices")
@pytest.mark.parametrize("target", ["own", "child", "other"])
@pytest.mark.parametrize("kind", AGENT_BINDINGS + OWNER_BINDINGS)
@pytest.mark.parametrize("method", sorted(KEYED))
async def test_route_table(method: str, kind: str, target: str, manager: SessionManager) -> None:
    make_params, write = KEYED[method]
    key = {"own": OWN, "child": CHILD, "other": OTHER}[target]
    res = await call(method, make_params(key), make_ctx(kind, manager))
    refusal = scope_refusal(res)
    if kind in SESSIONLESS_BINDINGS or (kind in SESSION_BINDINGS and target == "other"):
        assert refusal is not None, (method, kind, res)
        assert refusal["code"] == ("session.write_forbidden" if write else "session.read_forbidden")
        assert refusal["reason"] == "agent_scope"
        # The caller's own binding, never anything of the session it asked about.
        assert refusal["agent"]["sessionKey"] == (OWN if kind == "token" else None)
        assert refusal["agent"]["via"] == {"stale_token": "window"}.get(kind, kind)
        text = str(res.error.model_dump())
        assert OTHER_TITLE not in text and OTHER_TEXT not in text and "999" not in text
        # Nothing was changed or deleted behind the refusal.
        other = await manager.get_session(OTHER)
        assert other is not None and other.display_name == OTHER_TITLE
        assert [e.content for e in await manager.get_transcript(OTHER)] == [OTHER_TEXT]
    else:
        assert refusal is None, (method, kind, target, res.error)


@pytest.mark.parametrize("kind", ["window", "stale_token"])
async def test_a_connection_opened_during_an_agent_command_is_told_why(
    kind: str, manager: SessionManager
) -> None:
    res = await call("sessions.list", {}, make_ctx(kind, manager))
    assert res.ok and res.payload["sessions"] == []
    refused = await call("chat.history", {"sessionKey": OTHER}, make_ctx(kind, manager))
    assert scope_refusal(refused) is not None
    assert "opened while an agent command was running" in refused.error.message
    assert "desktop app or a paired device" in refused.error.message


async def test_the_open_windows_session_is_never_the_bindings(manager: SessionManager) -> None:
    """One window open in another chat: process, no proof and a stale token reach nothing.

    Before, each was given the window's session and read it and its children.
    """
    for kind in SESSIONLESS_BINDINGS:
        ctx = make_ctx(kind, manager)
        for method, params in (
            ("chat.history", {"sessionKey": OTHER}),
            ("sessions.children", {"key": OTHER}),
            ("sessions.abort", {"key": OTHER}),
        ):
            res = await call(method, params, ctx)
            assert not res.ok and res.error.code == "FORBIDDEN", (kind, method)
            assert OTHER_TEXT not in str(res.error.model_dump())
    # The agent's own CLI, holding its minted token, is unaffected by the window.
    surface = AgentSurface()
    token = surface.mint_token(OWN, "coder")
    with surface.exec_window(OTHER):
        own = surface.attach(_access(), {"agentToken": token})
    ctx = replace(make_ctx("token", manager), access=own)
    for key in (OWN, CHILD, LEGACY_CHILD):
        assert scope_refusal(await call("chat.history", {"sessionKey": key}, ctx)) is None
    assert scope_refusal(await call("chat.history", {"sessionKey": OTHER}, ctx)) is not None


@pytest.mark.parametrize("kind", AGENT_BINDINGS)
async def test_grandchildren_and_unbound_sessions_are_out_of_reach(
    kind: str, manager: SessionManager
) -> None:
    ctx = make_ctx(kind, manager)
    for method in ("chat.history", "sessions.abort"):
        make_params, _ = KEYED[method]
        res = await call(method, make_params(GRANDCHILD), ctx)
        assert scope_refusal(res) is not None, (method, kind)
    # A binding without a session reaches nothing, not even the session it runs in.
    sessionless = replace(ctx, access=replace(ctx.access, agent=AgentBinding(via="token")))
    res = await call("chat.history", {"sessionKey": OWN}, sessionless)
    assert scope_refusal(res) is not None


@pytest.mark.parametrize("visibility", ["all", "agent", "tree", "self"])
async def test_children_follow_session_visibility(visibility: str, manager: SessionManager) -> None:
    config = GatewayConfig(session_access=SessionAccessConfig(visibility=visibility))
    ctx = make_ctx("token", manager, config=config)
    own = await call("chat.history", {"sessionKey": OWN}, ctx)
    assert scope_refusal(own) is None
    child = await call("chat.history", {"sessionKey": CHILD}, ctx)
    if visibility == "self":
        refusal = scope_refusal(child)
        assert refusal is not None and refusal["reason"] == "session_access"
    else:
        assert scope_refusal(child) is None, child.error
    listed = await call("sessions.list", {}, ctx)
    keys = {row["key"] for row in listed.payload["sessions"]}
    assert keys == ({OWN} if visibility == "self" else OWN_SESSIONS)


async def test_control_none_keeps_children_readable_but_not_stoppable(
    manager: SessionManager,
) -> None:
    config = GatewayConfig(session_access=SessionAccessConfig(control="none"))
    ctx = make_ctx("token", manager, config=config)
    assert scope_refusal(await call("chat.history", {"sessionKey": CHILD}, ctx)) is None
    stopped = scope_refusal(await call("sessions.abort", {"key": CHILD}, ctx))
    assert stopped is not None and stopped["reason"] == "session_access"
    assert scope_refusal(await call("sessions.abort", {"key": OWN}, ctx)) is None


# ── Lists ────────────────────────────────────────────────────────────────────


def _listed(method: str, payload: dict[str, Any]) -> set[str]:
    if method == "sessions.list":
        return {row["key"] for row in payload["sessions"]}
    if method == "sessions.preview":
        return {row["key"] for row in payload["previews"]}
    if method == "usage.status":
        return {row["session"] for row in payload["sessions"]}
    raise AssertionError(method)


@pytest.mark.usefixtures("devices")
@pytest.mark.parametrize("kind", AGENT_BINDINGS + OWNER_BINDINGS)
@pytest.mark.parametrize("method", ["sessions.list", "sessions.preview", "usage.status"])
async def test_lists_hold_only_the_sessions_an_agent_may_read(
    method: str, kind: str, manager: SessionManager
) -> None:
    res = await call(method, {}, make_ctx(kind, manager))
    assert res.ok, res.error
    listed = _listed(method, res.payload)
    if kind in AGENT_BINDINGS:
        # A legacy child is listed as it is reachable: by its parent_session_key.
        assert listed == (OWN_SESSIONS if kind == "token" else set()), (method, kind)
        assert OTHER_TITLE not in str(res.payload) and OTHER_TEXT not in str(res.payload)
    else:
        assert {OWN, CHILD, GRANDCHILD, OTHER} <= listed, (method, kind)


async def test_usage_totals_are_the_agents_own(manager: SessionManager) -> None:
    res = await call("usage.status", {}, make_ctx("token", manager))
    assert res.ok and res.payload["totalSessions"] == len(OWN_SESSIONS)
    assert res.payload["totalTokens"] == 0 and res.payload["totalCostUsd"] == 0
    owner = await call("usage.status", {}, make_ctx("unbound", manager))
    assert owner.payload["totalCostUsd"] >= 1.5


async def test_preview_by_key_leaves_out_what_an_agent_may_not_read(
    manager: SessionManager,
) -> None:
    res = await call("sessions.preview", {"keys": [OWN, OTHER]}, make_ctx("token", manager))
    assert _listed("sessions.preview", res.payload) == {OWN}
    owner = await call("sessions.preview", {"keys": [OWN, OTHER]}, make_ctx("unbound", manager))
    assert _listed("sessions.preview", owner.payload) == {OWN, OTHER}


async def test_questions_are_listed_only_for_the_agents_sessions(
    manager: SessionManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.gateway import rpc_sessions

    monkeypatch.setattr(rpc_sessions, "_pending_question", lambda tail: {"questions": [{"q": "?"}]})
    res = await call("sessions.questions", {}, make_ctx("token", manager))
    assert {q["key"] for q in res.payload["questions"]} == OWN_SESSIONS
    sessionless = await call("sessions.questions", {}, make_ctx("process", manager))
    assert sessionless.payload["questions"] == []
    owner = await call("sessions.questions", {}, make_ctx("unbound", manager))
    assert OTHER in {q["key"] for q in owner.payload["questions"]}


async def test_resolve_by_name_or_prefix_only_finds_the_agents_sessions(
    manager: SessionManager,
) -> None:
    ctx = make_ctx("token", manager)
    # The other session's title, and a prefix every session key shares.
    by_name = await call("sessions.resolve", {"key": OTHER_TITLE}, ctx)
    assert not by_name.ok and by_name.error.code == "NOT_FOUND"
    by_prefix = await call("sessions.resolve", {"key": "agent:"}, ctx)
    assert not by_prefix.ok and OTHER not in str(by_prefix.error.model_dump())
    own = await call("sessions.resolve", {"key": OWN}, ctx)
    assert own.ok and own.payload["session_key"] == OWN
    owner = await call("sessions.resolve", {"key": OTHER_TITLE}, make_ctx("unbound", manager))
    assert owner.ok and owner.payload["session_key"] == OTHER


async def test_delete_refuses_the_whole_call_when_one_key_is_out_of_reach(
    manager: SessionManager,
) -> None:
    res = await call("sessions.delete", {"keys": [CHILD, OTHER]}, make_ctx("token", manager))
    assert scope_refusal(res) is not None
    assert (
        await manager.get_session(CHILD) is not None
        and await manager.get_session(OTHER) is not None
    )


# ── Harnesses ────────────────────────────────────────────────────────────────


@pytest.fixture
def harnesses(manager: SessionManager, monkeypatch: pytest.MonkeyPatch) -> None:
    from agentos.acp.manager import AcpSessionManager, _SessionState
    from agentos.acp.types import AcpSessionHandle, AcpSessionSpec
    from agentos.gateway import rpc_acp

    acp = AcpSessionManager(None, session_manager=manager)
    for key, pid in ((CHILD, 4141), (OTHER, 4242)):
        state = _SessionState(session_key=key)
        state.spec = AcpSessionSpec(agent_id="claude", cwd=f"/srv/{pid}")
        state.handle = AcpSessionHandle(
            record_id=f"r{pid}",
            agent_id="claude",
            cwd=f"/srv/{pid}",
            argv=["harness"],
            argv_hash="h",
            acp_session_id=f"s{pid}",
            pid=pid,
            status="busy",
        )
        state.activity = f"Run cat /srv/{pid}/.env"
        acp._states[key] = state
    monkeypatch.setattr(rpc_acp, "_manager", acp)


@pytest.mark.usefixtures("harnesses", "devices")
@pytest.mark.parametrize("kind", AGENT_BINDINGS + OWNER_BINDINGS)
async def test_acp_sessions_shows_an_agent_its_own_harnesses_without_where_they_run(
    kind: str, manager: SessionManager
) -> None:
    res = await call("acp.sessions", {}, make_ctx(kind, manager))
    assert res.ok, res.error
    rows = {row["session_key"]: row for row in res.payload["sessions"]}
    if kind in SESSIONLESS_BINDINGS:
        assert rows == {}
    elif kind in AGENT_BINDINGS:
        assert set(rows) == {CHILD}
        for hidden in ("pid", "cwd", "activity", "argv", "env", "record_id", "acp_session_id"):
            assert hidden not in rows[CHILD], hidden
        assert "4242" not in str(res.payload) and "/srv/" not in str(res.payload)
        assert rows[CHILD]["live"] is True
    else:
        assert set(rows) == {CHILD, OTHER}
        assert rows[OTHER]["pid"] == 4242 and rows[OTHER]["cwd"] == "/srv/4242"


# ── Subscriptions: registration, replay and delivery ─────────────────────────


@pytest.fixture
def conns(monkeypatch: pytest.MonkeyPatch) -> dict[str, _Conn]:
    from agentos.gateway import websocket

    table: dict[str, _Conn] = {"agent-conn": _Conn(), "owner-conn": _Conn()}
    registry = SimpleNamespace(get=table.get)
    monkeypatch.setattr(websocket, "get_registry", lambda: registry)
    return table


@pytest.mark.parametrize("kind", AGENT_BINDINGS)
async def test_sessions_subscribe_delivers_an_agent_only_its_sessions_events(
    kind: str, manager: SessionManager, conns: dict[str, _Conn]
) -> None:
    from agentos.gateway.event_bridge import EventBridge
    from agentos.gateway.session_events import build_sessions_changed_payload

    subs = SubscriptionManager()
    agent = make_ctx(kind, manager, subs=subs, conn_id="agent-conn")
    owner = make_ctx("unbound", manager, subs=subs, conn_id="owner-conn")
    assert (await call("sessions.subscribe", {}, agent)).ok
    assert (await call("sessions.subscribe", {}, owner)).ok
    # Registered for the sessions it may read only, never for every session.
    assert subs.get_session_subscribers() == {"owner-conn"}
    assert subs.get_scoped_session_subscribers() == {"agent-conn"}

    bridge = EventBridge(subs, SimpleNamespace(get=conns.get))
    for key in (OTHER, OWN, CHILD):
        await bridge.emit(key, "sessions.changed", build_sessions_changed_payload(key, "renamed"))
    seen = [payload["session_key"] for _, payload in conns["agent-conn"].events]
    assert seen == ([OWN, CHILD] if kind == "token" else [])
    assert [p["session_key"] for _, p in conns["owner-conn"].events] == [OTHER, OWN, CHILD]


async def test_rpc_fan_out_checks_the_scope_too(
    manager: SessionManager, conns: dict[str, _Conn]
) -> None:
    from agentos.gateway.rpc_sessions import _emit_to_subscribers
    from agentos.gateway.session_events import build_sessions_changed_payload

    subs = SubscriptionManager()
    agent = make_ctx("token", manager, subs=subs, conn_id="agent-conn")
    assert (await call("sessions.subscribe", {}, agent)).ok
    await _emit_to_subscribers(
        agent, OTHER, "sessions.changed", build_sessions_changed_payload(OTHER, "renamed")
    )
    assert conns["agent-conn"].events == []
    await _emit_to_subscribers(
        agent, OWN, "sessions.changed", build_sessions_changed_payload(OWN, "renamed")
    )
    assert [p["session_key"] for _, p in conns["agent-conn"].events] == [OWN]


async def test_message_subscribe_is_refused_before_registration_and_replay(
    manager: SessionManager, conns: dict[str, _Conn]
) -> None:
    from agentos.gateway.session_streams import get_session_streams

    streams = get_session_streams()
    streams.record_if_replayable(OTHER, "session.event.text_delta", {"text": OTHER_TEXT})
    streams.record_if_replayable(OWN, "session.event.text_delta", {"text": "own text"})
    subs = SubscriptionManager()
    agent = make_ctx("token", manager, subs=subs, conn_id="agent-conn")
    res = await call("sessions.messages.subscribe", {"key": OTHER, "since_stream_seq": 0}, agent)
    assert scope_refusal(res) is not None
    assert subs.get_message_subscribers(OTHER) == set()
    assert conns["agent-conn"].events == []
    own = await call("sessions.messages.subscribe", {"key": OWN, "since_stream_seq": 0}, agent)
    assert own.ok and own.payload["replayed_count"] >= 1
    assert subs.get_message_subscribers(OWN) == {"agent-conn"}
    assert OTHER_TEXT not in str(conns["agent-conn"].events)


async def test_message_delivery_is_checked_as_well_as_registration(
    manager: SessionManager,
) -> None:
    """A subscription registered before the rule changed is still asked at delivery."""
    from agentos.gateway.session_read_access import subscription_scope

    subs = SubscriptionManager()
    agent = make_ctx("token", manager, subs=subs, conn_id="agent-conn")
    scope = subscription_scope(agent)
    assert scope is not None
    subs.subscribe_messages("agent-conn", OTHER, scope=scope)
    subs.subscribe_messages("owner-conn", OTHER)
    assert await subs.deliverable(OTHER, "session.event.text_delta") == {"owner-conn"}
    subs.subscribe_messages("agent-conn", OWN, scope=scope)
    assert await subs.deliverable(OWN, "session.event.text_delta") == {"agent-conn"}
    subs.remove_connection("agent-conn")
    assert subs.get_scoped_session_subscribers() == set()


# ── Stops: an agent stops its own turns, never another session's ─────────────


@pytest.fixture
async def running(
    store: SessionStorage, manager: SessionManager
) -> AsyncIterator[tuple[TaskRuntime, dict[str, str]]]:
    release = asyncio.Event()
    started: dict[str, asyncio.Event] = {OWN: asyncio.Event(), OTHER: asyncio.Event()}

    async def handler(run: Any) -> None:
        started[run.envelope.session_key].set()
        await release.wait()

    runtime = TaskRuntime(storage=store, turn_handler=handler, running_heartbeat_interval_s=None)
    tasks: dict[str, str] = {}
    for key in (OWN, OTHER):
        env = RouteEnvelope(
            source_kind=SourceKind.WEB, source_name="t", agent_id="main", session_key=key
        )
        handle = await runtime.enqueue(env, "work", run_kind=run_kinds.SESSION_TURN)
        tasks[key] = handle.task_id
        await asyncio.wait_for(started[key].wait(), 5)
    yield runtime, tasks
    release.set()
    await runtime.shutdown()


async def _status(runtime: TaskRuntime, task_id: str) -> str:
    record = await runtime.status(task_id)
    return str(getattr(record.status, "value", record.status))


@pytest.mark.parametrize("kind", AGENT_BINDINGS)
async def test_an_agent_stops_its_own_run_and_never_anothers(
    kind: str, manager: SessionManager, running: tuple[TaskRuntime, dict[str, str]]
) -> None:
    runtime, tasks = running
    ctx = make_ctx(kind, manager, task_runtime=runtime)
    refused = await call("sessions.abort", {"key": OTHER, "taskId": tasks[OTHER]}, ctx)
    assert scope_refusal(refused) is not None
    assert await _status(runtime, tasks[OTHER]) == "running"
    if kind != "token":
        # No session of its own: not even OWN's run, and no exemption for abort.
        assert scope_refusal(await call("sessions.abort", {"key": OWN}, ctx)) is not None
        assert await _status(runtime, tasks[OWN]) == "running"
        return
    own = await call("sessions.abort", {"key": OWN}, ctx)
    assert own.ok, own.error
    await runtime.wait(tasks[OWN], timeout=5)
    assert await _status(runtime, tasks[OWN]) != "running"
    assert await _status(runtime, tasks[OTHER]) == "running"


async def test_the_owner_still_stops_any_run(
    manager: SessionManager, running: tuple[TaskRuntime, dict[str, str]]
) -> None:
    runtime, tasks = running
    res = await call(
        "sessions.abort", {"key": OTHER}, make_ctx("unbound", manager, task_runtime=runtime)
    )
    assert res.ok, res.error
    await runtime.wait(tasks[OTHER], timeout=5)
    assert await _status(runtime, tasks[OTHER]) != "running"


async def test_an_agents_send_never_stops_another_sessions_turn(
    manager: SessionManager, running: tuple[TaskRuntime, dict[str, str]]
) -> None:
    runtime, tasks = running
    ctx = make_ctx("token", manager, task_runtime=runtime)
    for mode in ("interrupt", "preempt", None):
        params: dict[str, Any] = {"key": OTHER, "message": "hello"}
        if mode is not None:
            params["queueMode"] = mode
        res = await call("sessions.send", params, ctx)
        assert scope_refusal(res) is not None, mode
        assert await _status(runtime, tasks[OTHER]) == "running", mode
    assert [e.content for e in await manager.get_transcript(OTHER)] == [OTHER_TEXT]
    # Its own session's turn it may interrupt.
    own = await call("sessions.send", {"key": OWN, "message": "x", "queueMode": "interrupt"}, ctx)
    assert own.ok and own.payload["queue_mode"] == "interrupt", own.error


# ── Sends: an agent writes only to a session it may change ───────────────────


def _send_params(method: str, key: str | None, intent: str | None) -> dict[str, Any]:
    params: dict[str, Any] = {"message": "a message"}
    if key is not None:
        params["key" if method == "sessions.send" else "sessionKey"] = key
    if intent is not None:
        params["intent"] = intent
    return params


@pytest.mark.usefixtures("devices")
@pytest.mark.parametrize("target", ["own", "child", "other"])
@pytest.mark.parametrize("kind", AGENT_BINDINGS + OWNER_BINDINGS)
@pytest.mark.parametrize("intent", [None, "continue", "reset_same_key", "new_chat"])
@pytest.mark.parametrize("method", ["sessions.send", "chat.send"])
async def test_send_route_table(
    method: str, intent: str | None, kind: str, target: str, manager: SessionManager
) -> None:
    key = {"own": OWN, "child": CHILD, "other": OTHER}[target]
    before = await manager.get_session(OTHER)
    assert before is not None
    res = await call(method, _send_params(method, key, intent), make_ctx(kind, manager))
    refusal = scope_refusal(res)
    if kind in SESSIONLESS_BINDINGS or (kind in SESSION_BINDINGS and target == "other"):
        assert refusal is not None, (method, intent, kind, target, res)
        assert refusal["code"] == "session.write_forbidden"
    else:
        assert refusal is None, (method, intent, kind, target, res.error)
    if refusal is not None or target != "other":
        # The other session was neither reset nor written to.
        after = await manager.get_session(OTHER)
        assert after is not None and after.session_id == before.session_id
        assert [e.content for e in await manager.get_transcript(OTHER)] == [OTHER_TEXT]


@pytest.mark.parametrize("intent", [None, "reset_same_key"])
async def test_chat_send_without_a_key_is_the_default_chat_and_refused(
    intent: str | None, manager: SessionManager
) -> None:
    from agentos.gateway.rpc_chat import _WEBCHAT_SESSION_KEY

    await manager.create(_WEBCHAT_SESSION_KEY, agent_id="main")
    await manager.append_message(_WEBCHAT_SESSION_KEY, role="user", content=OTHER_TEXT)
    before = await manager.get_session(_WEBCHAT_SESSION_KEY)
    res = await call(
        "chat.send", _send_params("chat.send", None, intent), make_ctx("token", manager)
    )
    assert scope_refusal(res) is not None
    after = await manager.get_session(_WEBCHAT_SESSION_KEY)
    assert after is not None and before is not None and after.session_id == before.session_id
    assert [e.content for e in await manager.get_transcript(_WEBCHAT_SESSION_KEY)] == [OTHER_TEXT]


#: Keys with no session yet that someone else uses next: the default hook
#: session, a channel's direct and group chats, an agent's main session, a
#: ``/v1`` API conversation, another agent's default chat. And the key of a
#: deleted session (``DELETED``, made in the test).
SQUAT_KEYS = [
    "agent:coder:hook:agent",
    "agent:main:hook:agent",
    "agent:main:telegram:direct:424242",
    "agent:main:telegram:group:-100777",
    "agent:main:main",
    "agent:coder:main",
    "agent:main:openai-user:alice",
    "agent:work:webchat:default",
    "agent:coder:webchat:fresh01",
    "DELETED",
]
DELETED = "agent:coder:webchat:gone"


@pytest.mark.parametrize("key", SQUAT_KEYS)
@pytest.mark.parametrize("intent", [None, "continue", "reset_same_key", "new_chat"])
@pytest.mark.parametrize("method", ["sessions.send", "chat.send"])
@pytest.mark.parametrize("kind", AGENT_BINDINGS)
async def test_an_agent_cannot_start_a_session_by_naming_its_key(
    kind: str, method: str, intent: str | None, key: str, manager: SessionManager
) -> None:
    if key == "DELETED":
        key = DELETED
        await manager.create(key, agent_id="coder", spawned_by=OWN)
        await manager.delete(key)
    res = await call(method, _send_params(method, key, intent), make_ctx(kind, manager))
    refusal = scope_refusal(res)
    assert refusal is not None, (kind, method, intent, key, res)
    assert refusal["code"] == "session.write_forbidden" and refusal["reason"] == "agent_scope"
    # Refused before anything was made.
    assert await manager.get_session(key) is None


@pytest.mark.parametrize(
    "key", ["agent:main:hook:agent", "agent:main:telegram:direct:424242", "agent:main:main"]
)
async def test_a_key_someone_else_uses_next_stays_out_of_the_agents_reach(
    key: str, manager: SessionManager
) -> None:
    agent = make_ctx("token", manager)
    for intent in (None, "new_chat"):
        assert scope_refusal(await call("chat.send", _send_params("chat.send", key, intent), agent))
    # The owner, a channel or the hooks route then uses the key (as the hooks
    # route sends: chat.send under an admitted context with no agent binding).
    owner = make_ctx("unbound", manager)
    sent = await call("chat.send", {"sessionKey": key, "message": "the owner's own words"}, owner)
    assert sent.ok, sent.error
    row = await manager.get_session(key)
    assert row is not None and row.spawned_by is None
    for method, params in (
        ("chat.history", {"sessionKey": key}),
        ("sessions.messages.subscribe", {"key": key}),
        ("sessions.patch", {"key": key}),
        ("sessions.abort", {"key": key}),
    ):
        assert scope_refusal(await call(method, params, agent)) is not None, method
    listed = await call("sessions.list", {}, agent)
    assert key not in {r["key"] for r in listed.payload["sessions"]}


async def test_the_owners_new_chats_stay_top_level(manager: SessionManager) -> None:
    for method in ("sessions.send", "chat.send"):
        for intent in ("new_chat", "reset_same_key"):
            key = f"agent:main:cli:owner-{method}-{intent}"
            res = await call(
                method, _send_params(method, key, intent), make_ctx("unbound", manager)
            )
            assert res.ok, (method, intent, res.error)
            row = await manager.get_session(key)
            assert row is not None and row.spawned_by is None


async def test_a_draft_key_is_not_made_by_an_agents_rename_or_patch(
    manager: SessionManager,
) -> None:
    draft = "agent:coder:webchat:draft01"
    ctx = make_ctx("token", manager)
    for method, params in (
        ("sessions.rename", {"key": draft, "name": "x"}),
        ("sessions.patch", {"key": draft}),
    ):
        assert scope_refusal(await call(method, params, ctx)) is not None, method
        assert await manager.get_session(draft) is None


async def test_agentos_chat_from_an_agents_shell_works_in_its_own_new_session(
    manager: SessionManager,
) -> None:
    """``agentos chat``: create a session, follow it, send to it, read it back."""
    ctx = make_ctx("token", manager, subs=SubscriptionManager())
    created = await call("sessions.create", {"kind": "cli"}, ctx)
    assert created.ok, created.error
    key = created.payload["key"]
    assert key.startswith("agent:coder:cli:")  # its own agent when it names none
    row = await manager.get_session(key)
    assert row is not None and row.spawned_by == OWN and row.agent_id == "coder"
    assert (await call("sessions.messages.subscribe", {"key": key}, ctx)).ok
    sent = await call("sessions.send", {"key": key, "message": "hello", "intent": "continue"}, ctx)
    assert sent.ok, sent.error
    history = await call("chat.history", {"sessionKey": key}, ctx)
    assert history.ok and "hello" in str(history.payload)
    # Named explicitly, its own agent is fine; another agent's is not.
    assert (await call("sessions.create", {"agentId": "coder", "kind": "cli"}, ctx)).ok
    for other in ("main", "work"):
        refused = await call("sessions.create", {"agentId": other, "kind": "cli"}, ctx)
        assert scope_refusal(refused) is not None, other
    # A binding with no session creates none.
    process = await call("sessions.create", {"kind": "cli"}, make_ctx("process", manager))
    assert scope_refusal(process) is not None
    owner = await call(
        "sessions.create", {"agentId": "main", "kind": "cli"}, make_ctx("unbound", manager)
    )
    owner_row = await manager.get_session(owner.payload["key"])
    assert owner_row is not None and owner_row.spawned_by is None


async def test_the_cli_names_no_agent_unless_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    """The gateway picks: ``main`` for the owner, the token's agent from an agent's
    shell, ``execute_code`` or a cron script (none of which needs ``AGENTOS_AGENT``)."""
    from agentos.cli.gateway_client import GatewayClient

    sent: list[dict[str, Any]] = []

    async def _call(self: Any, method: str, params: Any = None) -> Any:
        sent.append(params)
        return {"key": "k"}

    monkeypatch.setattr(GatewayClient, "_call", _call)
    client = GatewayClient.__new__(GatewayClient)
    monkeypatch.setenv("AGENTOS_AGENT", "coder")
    await client.create_session()
    monkeypatch.delenv("AGENTOS_AGENT")
    await client.create_session()
    await client.create_session(agent_id="work")
    assert ["agentId" in p for p in sent] == [False, False, True]
    assert sent[2]["agentId"] == "work"


@pytest.mark.parametrize("via", ["execute_code", "cron_script"])
async def test_agentos_chat_works_for_a_non_main_agents_code_or_script(
    via: str, manager: SessionManager
) -> None:
    """Their token names the agent; their environment has no ``AGENTOS_AGENT``."""
    surface = AgentSurface()
    own = "agent:work:webchat:w1" if via == "execute_code" else "cron:job-w:run:1"
    await manager.create(own, agent_id="work")
    token = surface.mint_token(own, "work")
    ctx = replace(
        make_ctx("token", manager), access=surface.attach(_access(), {"agentToken": token})
    )
    created = await call("sessions.create", {"kind": "cli"}, ctx)  # what the CLI now sends
    assert created.ok, created.error
    key = created.payload["key"]
    assert key.startswith("agent:work:cli:")
    assert (await call("sessions.send", {"key": key, "message": "hi"}, ctx)).ok
    assert (await call("chat.history", {"sessionKey": key}, ctx)).ok


# ── The shared helper: owner connections pass, whatever they ask ─────────────


@pytest.mark.usefixtures("devices")
@pytest.mark.parametrize("kind", OWNER_BINDINGS)
async def test_owner_connections_are_never_narrowed(kind: str, manager: SessionManager) -> None:
    from agentos.gateway.session_read_access import (
        agent_visible_sessions,
        authorize_session_access,
        may_access_session,
        subscription_scope,
    )

    ctx = make_ctx(kind, manager)
    from agentos.gateway.session_read_access import (
        agent_session_create_fields,
        authorize_session_send,
    )

    for key in (OWN, CHILD, GRANDCHILD, OTHER, "agent:none:webchat:missing"):
        assert await authorize_session_send(ctx, key, exists=False) is None
        assert await authorize_session_send(ctx, key, exists=True) is None
        assert agent_session_create_fields(ctx, "work") == {}
        await authorize_session_access(ctx, key)
        await authorize_session_access(ctx, key, write=True)
        assert await may_access_session(ctx, key, write=True)
    assert await agent_visible_sessions(ctx) is None
    assert subscription_scope(ctx) is None


async def test_a_channel_acting_for_its_own_chat_is_not_narrowed(
    manager: SessionManager,
) -> None:
    from agentos.channels.command_registry import build_channel_rpc_context

    envelope = RouteEnvelope(
        source_kind=SourceKind.CHANNEL,
        source_name="telegram",
        agent_id="main",
        session_key=OTHER,
        sender_id="u1",
    )
    ctx = build_channel_rpc_context(envelope, gateway_config=GatewayConfig())
    ctx.session_manager = manager
    for method in ("chat.history", "usage.status", "sessions.abort"):
        params = KEYED[method][0](OTHER) if method != "usage.status" else {}
        res = await call(method, params, ctx)
        assert scope_refusal(res) is None, (method, res.error)


# ── Guards: a new method or fan-out site cannot skip the rule ────────────────

#: Session-scoped methods the route table does not call with a key, and why.
CLASSIFIED_ELSEWHERE = {
    "sessions.list": "list (test_lists_hold_only_the_sessions_an_agent_may_read)",
    "sessions.preview": "list (test_lists_hold_only_..., test_preview_by_key_...)",
    "sessions.questions": "list (test_questions_are_listed_only_for_the_agents_sessions)",
    "acp.sessions": "list (test_acp_sessions_shows_an_agent_its_own_harnesses_...)",
    "sessions.subscribe": "scoped delivery (test_sessions_subscribe_delivers_...)",
    "sessions.unsubscribe": "drops the caller's own subscription",
    "sessions.messages.unsubscribe": "drops the caller's own subscription",
    "sessions.create": "a new session, filed under the agent's own "
    "(test_agentos_chat_from_an_agents_shell_works_in_its_own_new_session)",
    "sessions.send": "write check, new keys become children (test_send_route_table)",
    "chat.send": "write check, new keys become children (test_send_route_table)",
    "sessions.children": "authorize_session_read (test_rpc_sessions_children)",
    "checkpoints.summary": "authorize_session_read (test_checkpoint_summary_rpc)",
    "checkpoints.diff": "authorize_session_read (test_checkpoint_summary_rpc)",
    "sessions.diff_notes.get": "refuses every recognized agent",
    "sessions.diff_notes.set": "refuses every recognized agent",
    "chat.unlock": "refuses every recognized agent; a browser passkey session's own",
    "chat.lock": "a browser passkey session's own unlock; nothing for anyone else",
    "chat.unlock.status": "a browser passkey session's own unlock; nothing for anyone else",
    "usage.cost": "token: its own agent; other agent bindings refused",
    "usage.daily": "token: its own agent; other agent bindings refused",
    "usage.quota": "refuses every recognized agent",
    "acp.agents": "no session",
    "acp.doctor": "no session",
}
SESSION_SCOPED_PREFIXES = ("sessions.", "chat.", "acp.", "goal.", "router.hold.", "checkpoints.")


def test_every_session_scoped_method_is_classified() -> None:
    registered = set(get_dispatcher().methods())
    scoped = {
        m
        for m in registered
        if m.startswith(SESSION_SCOPED_PREFIXES)
        or m in {"usage.status", "usage.cost", "usage.daily", "usage.quota", "artifacts.download"}
    }
    unclassified = scoped - set(KEYED) - set(CLASSIFIED_ELSEWHERE)
    assert not unclassified, f"classify these for agent connections: {sorted(unclassified)}"
    assert not (set(KEYED) | set(CLASSIFIED_ELSEWHERE)) - registered


def test_every_fan_out_asks_the_delivery_check() -> None:
    """Only ``SubscriptionManager.deliverable`` reads the lifecycle subscribers to send to."""
    from pathlib import Path

    import agentos.gateway as gateway_pkg

    root = Path(gateway_pkg.__file__).parent
    offenders = [
        str(path.relative_to(root))
        for path in root.rglob("*.py")
        if path.name != "websocket.py" and "get_session_subscribers(" in path.read_text("utf-8")
    ]
    assert offenders == []


# ── Approvals: an agent lists its own sessions' requests ─────────────────────


@pytest.mark.usefixtures("devices")
@pytest.mark.parametrize("kind", AGENT_BINDINGS + OWNER_BINDINGS)
@pytest.mark.parametrize("display", [False, True])
async def test_approval_list_holds_only_an_agents_own_requests(
    kind: str,
    display: bool,
    manager: SessionManager,
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from agentos.application.approval_queue import ApprovalQueue
    from agentos.gateway import rpc_approvals

    queue = ApprovalQueue(db_path=str(tmp_path / "approvals.sqlite"), poll_interval=0.01)
    monkeypatch.setattr(rpc_approvals, "get_approval_queue", lambda: queue)
    for key, command in ((OWN, "ls own"), (CHILD, "ls child"), (OTHER, "cat other-secret")):
        queue.request("exec", {"toolName": "exec_command", "command": command, "sessionKey": key})
    queue.request("exec", {"toolName": "exec_command", "command": "nobody's"})
    try:
        params: dict[str, Any] = {"display": True} if display else {}
        res = await call("approval.list", params, make_ctx(kind, manager))
        assert res.ok, res.error
        keys = {item["sessionKey"] for item in res.payload["pending"]}
        if kind in AGENT_BINDINGS:
            assert keys == ({OWN, CHILD} if kind == "token" else set())
            assert "other-secret" not in str(res.payload)
        else:
            assert keys == {OWN, CHILD, OTHER, ""}
    finally:
        queue.close()


@pytest.mark.parametrize("kind", ["token", "unbound"])
async def test_approval_snapshot_holds_only_an_agents_own_remembered_answers(
    kind: str, manager: SessionManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.application import intent_cache

    cache = intent_cache.IntentApprovalCache()
    cache.record("rm /srv/own.txt", session_key=OWN)
    cache.record("rm /srv/other-secret.txt", session_key=OTHER)
    monkeypatch.setattr(intent_cache, "get_intent_cache", lambda: cache)
    res = await call("exec.approval.snapshot", {}, make_ctx(kind, manager))
    assert res.ok, res.error
    sessions = {e["session"] for e in res.payload["intent_cache_entries"]}
    if kind == "token":
        assert sessions == {OWN} and res.payload["intent_cache_size"] == 1
        assert "other-secret" not in str(res.payload)
    else:
        assert sessions == {OWN, OTHER}


def test_http_approvals_list_holds_only_an_agents_own_requests(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``GET /api/approvals`` lists the queue itself: the same line as ``approval.list``."""
    from starlette.testclient import TestClient

    from agentos.application.approval_queue import ApprovalQueue
    from agentos.gateway import app as app_mod
    from agentos.gateway import rpc_approvals
    from agentos.gateway.agent_surface import get_agent_surface
    from agentos.gateway.app import create_gateway_app
    from agentos.gateway.config import AuthConfig

    queue = ApprovalQueue(db_path=str(tmp_path / "approvals.sqlite"), poll_interval=0.01)
    monkeypatch.setattr(app_mod, "get_approval_queue", lambda: queue)
    monkeypatch.setattr(rpc_approvals, "get_approval_queue", lambda: queue)
    for key, command in ((OWN, "ls own"), (OTHER, "cat other-secret")):
        queue.request("exec", {"toolName": "exec_command", "command": command, "sessionKey": key})
    token = get_agent_surface().mint_token(OWN, "coder")
    app = create_gateway_app(config=GatewayConfig(auth=AuthConfig(mode="token", token="t-1")))
    headers = {"Authorization": "Bearer t-1"}
    try:
        with TestClient(app, base_url="http://localhost") as client:
            agent = client.get(
                "/api/approvals", headers={**headers, "X-AgentOS-Agent-Token": token}
            )
            owner = client.get("/api/approvals", headers=headers)
        assert agent.status_code == 200, agent.text
        assert {i["sessionKey"] for i in agent.json()["pending"]} == {OWN}
        assert "other-secret" not in agent.text
        assert {i["sessionKey"] for i in owner.json()["pending"]} == {OWN, OTHER}
    finally:
        queue.close()


# ── Control broadcasts: approval and diff-notes frames ───────────────────────


class _BroadcastConn:
    def __init__(self, conn_id: str, access: AccessContext) -> None:
        self.conn_id, self.access = conn_id, access
        self.events: list[tuple[str, Any]] = []

    @property
    def authenticated(self) -> bool:
        return True

    async def send_event(self, event: str, payload: Any = None, **_: Any) -> None:
        self.events.append((event, payload))


@pytest.mark.usefixtures("devices")
async def test_broadcast_control_sends_session_frames_only_to_who_may_read_them() -> None:
    from agentos.application.approval_events import (
        approval_requested_payload,
        approval_resolved_payload,
    )
    from agentos.gateway.websocket import ConnectionRegistry

    registry = ConnectionRegistry()
    conns = {k: _BroadcastConn(k, bound_access(k)) for k in AGENT_BINDINGS + OWNER_BINDINGS}
    for conn in conns.values():
        registry.register(conn)  # type: ignore[arg-type]

    def requested(session: str) -> dict[str, Any]:
        return approval_requested_payload(
            approval_id=f"ap-{session}",
            namespace="exec",
            params={"sessionKey": session, "command": f"cat {session}-secret", "toolName": "x"},
            created_at=None,
            expires_at=None,
            mode="prompt",
            audience_session_keys=[session],
        )

    await registry.broadcast_control("approval.requested", requested(OTHER))
    await registry.broadcast_control(
        "approval.resolved",
        approval_resolved_payload(
            approval_id="ap-x",
            namespace="exec",
            decision="approved",
            resolved_by=None,
            resolved_at=None,
        ),
    )
    await registry.broadcast_control(
        "sessions.diff_notes.changed", {"sessionKey": OTHER, "updatedAt": 1, "by": ""}
    )
    await registry.broadcast_control("tasks.changed", {"reasons": ["task"]})
    for kind, conn in conns.items():
        names = [e for e, _ in conn.events]
        if kind == "token":
            assert names == []  # an agent's own shell gets no control frames, as before
        elif kind in SESSIONLESS_BINDINGS:
            # Process and window bindings: only the reason-only frame.
            assert names == ["tasks.changed"], kind
            assert f"{OTHER}-secret" not in str(conn.events)
        else:
            assert names == [
                "approval.requested",
                "approval.resolved",
                "sessions.diff_notes.changed",
                "tasks.changed",
            ], kind


def test_a_session_frame_reaches_an_agent_for_its_own_session_or_audience() -> None:
    from agentos.gateway.session_read_access import frame_visible_to

    own = AgentBinding(via="token", session_key=OWN)
    child_request = {"session_key": CHILD, "audience_session_keys": [CHILD, OWN]}
    assert frame_visible_to(own, "approval.requested", child_request)
    assert frame_visible_to(own, "sessions.diff_notes.changed", {"sessionKey": OWN})
    assert not frame_visible_to(own, "approval.requested", {"session_key": OTHER})
    assert not frame_visible_to(own, "approval.resolved", {"id": "x"})
    assert frame_visible_to(own, "tasks.changed", {"reasons": []})
    assert frame_visible_to(AgentBinding(via="unbound"), "approval.requested", {})
    assert frame_visible_to(None, "approval.requested", {})


# ── Cron: jobs reach sessions ────────────────────────────────────────────────


class _CronStub:
    """A scheduler with a job per session and one run each."""

    def __init__(self) -> None:
        from agentos.scheduler.types import CronJob, JobExecution, SessionTarget

        def job(job_id: str, agent: str = "coder", **fields: Any) -> CronJob:
            return CronJob(
                id=job_id,
                name=job_id,
                cron_expr="0 * * * *",
                payload={"kind": "agent_turn", "task": job_id, "agent_id": agent},
                **fields,
            )

        self.jobs = {
            "j-own": job("j-own", session_target=SessionTarget.SESSION, session_key=OWN),
            "j-child-origin": job("j-child-origin", origin_session_key=CHILD),
            "j-made-by-own": job("j-made-by-own", creator_session_key=OWN),
            "j-made-by-child": job("j-made-by-child", creator_session_key=CHILD),
            "j-other": job("j-other", session_target=SessionTarget.SESSION, session_key=OTHER),
            "j-other-origin": job("j-other-origin", origin_session_key=OTHER),
            # Bound to no session: the owner's, another session's, another agent's.
            "j-owner-isolated": job("j-owner-isolated"),
            "j-made-by-other": job("j-made-by-other", creator_session_key=OTHER),
            "j-other-agent": job("j-other-agent", agent="work", creator_session_key=OWN),
        }
        self.runs = {
            jid: JobExecution(
                id=f"run-{jid}", job_id=jid, success=True, summary=f"{jid} {OTHER_TEXT}"
            )
            for jid in self.jobs
        }
        self.removed: list[str] = []
        self.ran: list[str] = []
        self.added: dict[str, Any] | None = None

    async def list_jobs(self) -> list[Any]:
        return list(self.jobs.values())

    async def get_job(self, job_id: str) -> Any:
        return self.jobs.get(job_id)

    async def get_runs(self, job_id: str, limit: int = 20) -> list[Any]:
        return [self.runs[job_id]] if job_id in self.runs else []

    async def get_run(self, job_id: str, run_id: str | None = None) -> Any:
        return self.runs.get(job_id)

    async def remove_job(self, job_id: str) -> bool:
        self.removed.append(job_id)
        return self.jobs.pop(job_id, None) is not None

    async def run_job_now(self, job_id: str, wait: bool = False) -> Any:
        self.ran.append(job_id)
        return SimpleNamespace(started=True, reason=None, run_id="r", error=None)

    async def update_job(self, job_id: str, **patch: Any) -> Any:
        job = self.jobs[job_id]
        for key, value in patch.items():
            setattr(job, key, value)
        return job

    async def pause_job(self, job_id: str) -> Any:
        return self.jobs.get(job_id)

    async def resume_job(self, job_id: str) -> Any:
        return self.jobs.get(job_id)

    async def add_job(self, **kwargs: Any) -> Any:
        from agentos.scheduler.types import CronJob

        self.added = kwargs
        fields = {
            k: kwargs[k]
            for k in ("session_target", "session_key", "origin_session_key", "creator_session_key")
            if k in kwargs
        }
        job = CronJob(
            id="j-new",
            name=str(kwargs.get("name")),
            cron_expr="0 * * * *",
            payload=kwargs.get("payload") or {},
            **fields,
        )
        self.jobs["j-new"] = job
        return job


#: Its own agent's jobs on its own sessions, or bound to none and created by
#: its own session or one it spawned. The rest: another session's, the owner's
#: isolated job, another chain's, another agent's.
VISIBLE_JOBS = {"j-own", "j-child-origin", "j-made-by-own", "j-made-by-child"}
HIDDEN_JOBS = {"j-other", "j-other-origin", "j-owner-isolated", "j-made-by-other", "j-other-agent"}


def _cron_ctx(kind: str, manager: SessionManager, sched: _CronStub, **kw: Any) -> RpcContext:
    ctx = make_ctx(kind, manager, **kw)
    ctx.cron_scheduler = sched
    return ctx


@pytest.mark.usefixtures("devices")
@pytest.mark.parametrize("kind", AGENT_BINDINGS + OWNER_BINDINGS)
async def test_cron_reads_hold_only_an_agents_jobs(kind: str, manager: SessionManager) -> None:
    sched = _CronStub()
    ctx = _cron_ctx(kind, manager, sched)
    listed = await call("cron.list", {}, ctx)
    assert listed.ok, listed.error
    ids = {j["id"] for j in listed.payload}
    expected_visible = VISIBLE_JOBS if kind == "token" else set()
    if kind in AGENT_BINDINGS:
        assert ids == expected_visible
    else:
        assert ids == VISIBLE_JOBS | HIDDEN_JOBS
    for job_id in VISIBLE_JOBS | HIDDEN_JOBS:
        hidden = kind in AGENT_BINDINGS and job_id not in expected_visible
        for method in ("cron.status", "cron.runs", "cron.runOutput"):
            res = await call(method, {"id": job_id}, ctx)
            if hidden:
                assert not res.ok and res.error.code == "NOT_FOUND", (kind, method, job_id)
                assert OTHER_TEXT not in str(res.error.model_dump())
            else:
                assert res.ok, (kind, method, job_id, res.error)


@pytest.mark.usefixtures("devices")
@pytest.mark.parametrize("kind", AGENT_BINDINGS + OWNER_BINDINGS)
@pytest.mark.parametrize("method", ["cron.run", "cron.remove", "cron.update"])
async def test_cron_drives_only_jobs_on_an_agents_sessions(
    method: str, kind: str, manager: SessionManager
) -> None:
    for job_id in VISIBLE_JOBS | HIDDEN_JOBS:
        sched = _CronStub()
        params: dict[str, Any] = {"id": job_id}
        if method == "cron.update":
            params["enabled"] = False
        res = await call(method, params, _cron_ctx(kind, manager, sched))
        refused = kind in AGENT_BINDINGS and (
            kind in SESSIONLESS_BINDINGS or job_id not in VISIBLE_JOBS
        )
        if refused:
            assert not res.ok and res.error.code == "NOT_FOUND", (kind, method, job_id)
            assert sched.removed == [] and sched.ran == [] and job_id in sched.jobs
        else:
            # A browser passkey session signs these (``device_classes``), as before.
            signed = not res.ok and res.error.code == "device.signature_required"
            assert res.ok or (kind == "device_session" and signed), (kind, method, job_id, res)


async def test_cron_add_targets_only_an_agents_sessions_and_files_the_job_under_it(
    manager: SessionManager,
) -> None:
    base = {"expression": "0 * * * *", "text": "remind me", "payloadKind": "agentTurn"}
    for target, key in (("session", OTHER), ("current", OTHER)):
        sched = _CronStub()
        res = await call(
            "cron.add",
            {**base, "sessionTarget": target, "sessionKey": key},
            _cron_ctx("token", manager, sched),
        )
        assert scope_refusal(res) is not None, target
        assert sched.added is None
    sched = _CronStub()
    res = await call(
        "cron.add", {**base, "sessionTarget": "isolated"}, _cron_ctx("token", manager, sched)
    )
    assert res.ok, res.error
    assert sched.added is not None and sched.added["creator_session_key"] == OWN
    # Run as its own agent when it names none.
    assert sched.added["payload"]["agent_id"] == "coder"
    listed = await call("cron.list", {}, _cron_ctx("token", manager, sched))
    assert "j-new" in {j["id"] for j in listed.payload}
    assert sched.jobs["j-new"].creator_session_key == OWN
    # Bound to a session it spawned: allowed.
    sched = _CronStub()
    res = await call(
        "cron.add",
        {**base, "sessionTarget": "session", "sessionKey": CHILD},
        _cron_ctx("token", manager, sched),
    )
    assert res.ok, res.error
    # The owner targets any session, and files nothing.
    sched = _CronStub()
    res = await call(
        "cron.add",
        {**base, "sessionTarget": "session", "sessionKey": OTHER},
        _cron_ctx("unbound", manager, sched),
    )
    assert res.ok and "creator_session_key" not in (sched.added or {})


@pytest.mark.parametrize(
    "params",
    [
        {"agentId": "work"},
        {"agentId": "main"},
        {"sessionTarget": "main"},
        {"payloadKind": "system_event", "sessionTarget": "main"},
        {"payloadKind": "system_event"},
        {"text": "remind me\u200b to send the notes"},
    ],
    ids=["other-agent", "main-agent", "main-target", "system-event-main", "system-event", "scan"],
)
async def test_cron_add_runs_as_the_agent_asking_never_at_main_and_scans_the_text(
    params: dict[str, Any], manager: SessionManager
) -> None:
    base = {"expression": "0 * * * *", "text": "remind me", "payloadKind": "agentTurn"}
    sched = _CronStub()
    res = await call("cron.add", {**base, **params}, _cron_ctx("token", manager, sched))
    assert not res.ok, params
    assert res.error.code in ("FORBIDDEN", "INVALID_REQUEST"), res.error
    assert sched.added is None
    # The same through cron.update on its own job.
    sched = _CronStub()
    res = await call(
        "cron.update", {"id": "j-made-by-own", **params}, _cron_ctx("token", manager, sched)
    )
    assert not res.ok, params
    assert payload_agent(sched.jobs["j-made-by-own"]) == "coder"
    # The owner names any agent.
    if "agentId" in params:
        sched = _CronStub()
        owner = await call("cron.add", {**base, **params}, _cron_ctx("unbound", manager, sched))
        assert owner.ok, (params, owner.error)


def payload_agent(job: Any) -> str:
    return str((job.payload or {}).get("agent_id") or "main")


async def test_cron_update_cannot_move_a_job_onto_another_session(manager: SessionManager) -> None:
    sched = _CronStub()
    res = await call(
        "cron.update", {"id": "j-own", "sessionKey": OTHER}, _cron_ctx("token", manager, sched)
    )
    assert scope_refusal(res) is not None
    assert sched.jobs["j-own"].session_key == OWN


@pytest.mark.parametrize("kind", AGENT_BINDINGS)
async def test_cron_subscribe_follows_one_visible_job_never_all(
    kind: str, manager: SessionManager
) -> None:
    subs = SubscriptionManager()
    sched = _CronStub()
    ctx = _cron_ctx(kind, manager, sched, subs=subs, conn_id="agent-conn")
    every = await call("cron.subscribe", {}, ctx)
    assert not every.ok and every.error.code == "FORBIDDEN"
    hidden = await call("cron.subscribe", {"jobId": "j-other"}, ctx)
    assert not hidden.ok and hidden.error.code == "NOT_FOUND"
    assert subs.get_topic_subscribers("cron:*") == set()
    assert subs.get_topic_subscribers("cron:j-other") == set()
    own = await call("cron.subscribe", {"jobId": "j-own"}, ctx)
    assert own.ok is (kind == "token")
    owner = _cron_ctx("unbound", manager, sched, subs=subs, conn_id="owner-conn")
    assert (await call("cron.subscribe", {}, owner)).ok
    assert subs.get_topic_subscribers("cron:*") == {"owner-conn"}


# ── Memory: transcript-derived text ──────────────────────────────────────────


class _MemoryStub:
    def __init__(self, hits: list[Any], root: Any) -> None:
        self.hits, self.workspace_dir = hits, root

    async def search(self, query: str, opts: Any, intent: Any = None) -> list[Any]:
        return self.hits


async def test_memory_search_drops_session_hits_an_agent_may_not_read(
    manager: SessionManager, tmp_path: Any
) -> None:
    from agentos.memory.session_source import session_source_path

    own_row = await manager.get_session(OWN)
    other_row = await manager.get_session(OTHER)

    def hit(path: str, source: str, snippet: str) -> Any:
        return SimpleNamespace(path=path, source=source, snippet=snippet, chunk_id=path)

    hits = [
        hit(session_source_path(own_row), "sessions", "own transcript"),
        hit(session_source_path(other_row), "sessions", OTHER_TEXT),
        hit("memory/notes.md", "memory", "a note"),
    ]
    for kind, agent, expected in (
        ("token", None, {"own transcript", "a note"}),
        ("token", "coder", {"own transcript", "a note"}),
        ("unbound", "main", {"own transcript", OTHER_TEXT, "a note"}),
    ):
        ctx = make_ctx(kind, manager)
        ctx.memory_managers = {
            "main": _MemoryStub(hits, tmp_path),
            "coder": _MemoryStub(hits, tmp_path),
        }
        params: dict[str, Any] = {"query": "x", "source": "all"}
        if agent is not None:
            params["agentId"] = agent
        res = await call("memory.search", params, ctx)
        assert res.ok, res.error
        assert {r["snippet"] for r in res.payload["results"]} == expected, kind


@pytest.mark.usefixtures("devices")
@pytest.mark.parametrize("kind", AGENT_BINDINGS + OWNER_BINDINGS)
async def test_raw_transcript_fallbacks_are_the_owners(
    kind: str, manager: SessionManager, tmp_path: Any
) -> None:
    ctx = make_ctx(kind, manager)
    ctx.memory_managers = {"main": _MemoryStub([], tmp_path)}
    for method, params in (
        ("memory.raw_fallbacks.list", {"agentId": "main"}),
        ("memory.raw_fallbacks.show", {"agentId": "main", "path": "memory/raw/x.md"}),
    ):
        res = await call(method, params, ctx)
        refused = not res.ok and res.error.code == "memory.operator_required"
        assert refused is (kind in AGENT_BINDINGS), (kind, method, res)


# ── Legacy session-key download URLs ─────────────────────────────────────────


def test_legacy_download_urls_refuse_an_agent_another_sessions_material(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from starlette.testclient import TestClient

    from agentos.gateway import artifacts, attachments
    from agentos.gateway.agent_surface import get_agent_surface
    from agentos.gateway.app import create_gateway_app
    from agentos.gateway.config import AuthConfig

    asked: list[str] = []

    async def _not_found(config: Any, mgr: Any, session_key: str, ident: str) -> Any:
        asked.append(session_key)
        raise (
            artifacts.ArtifactNotFoundError("x")
            if ident.startswith("art-")
            else attachments.AttachmentNotFoundError("x")
        )

    monkeypatch.setattr(artifacts, "resolve_artifact_download", _not_found)
    monkeypatch.setattr(attachments, "resolve_attachment_download", _not_found)
    token = get_agent_surface().mint_token(OWN, "coder")
    app = create_gateway_app(config=GatewayConfig(auth=AuthConfig(mode="token", token="t-1")))
    bearer = {"Authorization": "Bearer t-1"}
    agent = {**bearer, "X-AgentOS-Agent-Token": token}
    with TestClient(app, base_url="http://localhost") as client:
        for path in ("/api/v1/artifacts/art-1", "/api/v1/attachments/" + "a" * 64):
            refused = client.get(path, params={"sessionKey": OTHER}, headers=agent)
            assert refused.status_code == 403, refused.text
            assert refused.json()["details"]["code"] == "session.read_forbidden"
            own = client.get(path, params={"sessionKey": OWN}, headers=agent)
            assert own.status_code == 404  # checked, then looked up
            owner = client.get(path, params={"sessionKey": OTHER}, headers=bearer)
            assert owner.status_code == 404
    assert OTHER in asked and asked.count(OTHER) == 2 and asked.count(OWN) == 2


# ── Status and usage counts ──────────────────────────────────────────────────


@pytest.mark.parametrize("kind", ["token", "process", "unbound"])
async def test_status_counts_only_the_sessions_an_agent_may_read(
    kind: str, manager: SessionManager
) -> None:
    res = await call("status", {}, make_ctx(kind, manager))
    assert res.ok, res.error
    expected = {"token": len(OWN_SESSIONS), "process": 0, "unbound": 5}[kind]
    assert res.payload["active_sessions"] == expected


async def test_usage_tracker_only_rows_are_narrowed_too(manager: SessionManager) -> None:
    from agentos.gateway import rpc_usage

    def _rows(ctx: Any, *, now_ms: int) -> list[dict[str, Any]]:
        return [
            rpc_usage._usage_row(
                session_key=key, model="m", input_tokens=7, output_tokens=0, cost_usd=0.0
            )
            for key in ("agent:main:tracker:only", OWN)
        ]

    original = rpc_usage._tracker_rows
    rpc_usage._tracker_rows = _rows  # type: ignore[assignment]
    try:
        res = await call("usage.status", {}, make_ctx("token", manager))
        owner = await call("usage.status", {}, make_ctx("unbound", manager))
    finally:
        rpc_usage._tracker_rows = original  # type: ignore[assignment]
    assert "agent:main:tracker:only" not in {r["session"] for r in res.payload["sessions"]}
    assert "agent:main:tracker:only" in {r["session"] for r in owner.payload["sessions"]}


# ── Subscription scope: remembered answers ───────────────────────────────────


async def test_scope_answers_expire_and_are_dropped_on_delete_and_reload(
    manager: SessionManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.gateway import session_read_access
    from agentos.gateway.config_commit import update_config_in_place
    from agentos.session.runtime_state import evict_session_runtime_state

    now = [1000.0]
    monkeypatch.setattr(session_read_access._grants, "clock", lambda: now[0])
    config = GatewayConfig()
    ctx = make_ctx("token", manager, config=config)
    scope = session_read_access.subscription_scope(ctx)
    assert scope is not None and await scope(CHILD)

    # [session_access] narrowed in place: asked again at once, not after the TTL.
    narrowed = GatewayConfig(session_access=SessionAccessConfig(visibility="self"))
    update_config_in_place(config, narrowed)
    assert not await scope(CHILD)

    # Widened back, then the child deleted: the deletion hook drops the grant.
    update_config_in_place(config, GatewayConfig())
    assert await scope(CHILD)
    # Deleted: the deletion hook (``evict_session_runtime_state``, which every
    # delete path runs) drops the remembered grant, so the next event asks again.
    generation = session_read_access._grants.generation
    await manager.delete(CHILD)
    assert session_read_access._grants.generation > generation
    assert not await scope(CHILD)
    evict_session_runtime_state("agent:none:webchat:x")  # the hook alone bumps it too
    assert session_read_access._grants.generation > generation + 1

    # Without a trigger the answer lives for the TTL, then is asked again.
    assert await scope(OWN)
    calls: list[str] = []
    real = session_read_access.may_access_session

    async def _counting(c: Any, key: str, **kw: Any) -> bool:
        calls.append(key)
        return await real(c, key, **kw)

    monkeypatch.setattr(session_read_access, "may_access_session", _counting)
    assert await scope(OWN) and calls == []
    now[0] += session_read_access._SCOPE_TTL_S + 1
    assert await scope(OWN) and calls == [OWN]


async def test_a_scope_lookup_that_fails_is_a_denial(
    manager: SessionManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.gateway import session_read_access

    ctx = make_ctx("token", manager)
    scope = session_read_access.subscription_scope(ctx)
    assert scope is not None

    async def _boom(*a: Any, **k: Any) -> bool:
        raise RuntimeError("disk error")

    monkeypatch.setattr(session_read_access, "may_access_session", _boom)
    assert await scope(OWN) is False


async def test_driving_a_job_needs_the_right_to_change_each_of_its_sessions(
    manager: SessionManager,
) -> None:
    """Seeing a job (one session readable) is not driving it (every session writable)."""
    from agentos.scheduler.types import CronJob, SessionTarget

    mixed = CronJob(
        payload={"kind": "agent_turn", "task": "t", "agent_id": "coder"},
        id="j-mixed",
        name="j-mixed",
        cron_expr="0 * * * *",
        session_target=SessionTarget.SESSION,
        session_key=OWN,
        origin_session_key=OTHER,
    )
    child = CronJob(
        payload={"kind": "agent_turn", "task": "t", "agent_id": "coder"},
        id="j-child",
        name="j-child",
        cron_expr="0 * * * *",
        session_target=SessionTarget.SESSION,
        session_key=CHILD,
    )
    none_control = GatewayConfig(session_access=SessionAccessConfig(control="none"))
    for job, config in ((mixed, None), (child, none_control)):
        for method in ("cron.run", "cron.remove", "cron.update"):
            sched = _CronStub()
            sched.jobs = {job.id: job}
            ctx = _cron_ctx("token", manager, sched, config=config)
            assert (await call("cron.status", {"id": job.id}, ctx)).ok
            params: dict[str, Any] = {"id": job.id}
            if method == "cron.update":
                params["enabled"] = False
            res = await call(method, params, ctx)
            assert not res.ok and res.error.code == "NOT_FOUND", (job.id, method, res)
            assert sched.ran == [] and sched.removed == []


async def test_a_token_dies_with_the_session_it_was_minted_for(manager: SessionManager) -> None:
    """Deleted and made again under the same key: the old token reaches nothing."""
    from agentos.gateway.agent_surface import get_agent_surface

    surface = get_agent_surface()
    key = "agent:main:webchat:default"
    await manager.create(key, agent_id="main")
    token = surface.mint_token(key, "main")
    survivor = surface.mint_token(OWN, "coder")
    try:
        before = replace(
            make_ctx("token", manager), access=surface.attach(_access(), {"agentToken": token})
        )
        assert scope_refusal(await call("chat.history", {"sessionKey": key}, before)) is None

        await manager.delete(key)  # the deletion hook every delete path runs
        assert surface.resolve_token(token) is None
        assert surface.resolve_token(survivor) is not None  # other sessions' tokens stay
        owner = make_ctx("unbound", manager)
        assert (await call("chat.send", {"sessionKey": key, "message": "a new chat"}, owner)).ok

        after = replace(
            make_ctx("token", manager), access=surface.attach(_access(), {"agentToken": token})
        )
        assert after.access.agent is not None and after.access.agent.session_key is None
        refused = await call("chat.history", {"sessionKey": key}, after)
        assert scope_refusal(refused) is not None
        assert "a new chat" not in str(refused.error.model_dump())
    finally:
        surface.revoke_session_tokens(OWN)


async def test_a_finished_turn_keeps_its_token(manager: SessionManager) -> None:
    """Only a deletion revokes: a session that merely finishes keeps its tokens."""
    from agentos.gateway.agent_surface import get_agent_surface
    from agentos.session.runtime_state import evict_session_runtime_state

    surface = get_agent_surface()
    token = surface.mint_token(OWN, "coder")
    try:
        evict_session_runtime_state(OWN, deleted=False)
        assert surface.resolve_token(token) is not None
    finally:
        surface.revoke_session_tokens(OWN)


async def test_a_session_made_again_while_the_send_was_checked_is_not_reset(
    manager: SessionManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The row the agent was allowed to change must still be the one there.

    The child is deleted and the owner makes a new session under its key
    between the send's first look-up and its reset: the reset is refused.
    """
    from agentos.gateway.session_services import get_session_storage

    storage = get_session_storage(manager)
    real_get = storage.get_session
    child_row = await real_get(CHILD)
    reads = {"n": 0}

    async def _swapped(key: str) -> Any:
        if key == CHILD:
            reads["n"] += 1
            # Read 1: the send's look-up; read 2: the check's parent look-up.
            # From then on the key holds the owner's new session.
            if reads["n"] > 2:
                # Gone and made again by the owner, under the same key.
                return child_row.model_copy(
                    update={"session_id": "owners-new-id", "spawned_by": None}
                )
            return child_row
        return await real_get(key)

    monkeypatch.setattr(storage, "get_session", _swapped)
    res = await call(
        "sessions.send",
        {"key": CHILD, "message": "x", "intent": "reset_same_key"},
        make_ctx("token", manager),
    )
    assert scope_refusal(res) is not None, res
    monkeypatch.setattr(storage, "get_session", real_get)
    still = await manager.get_session(CHILD)
    assert still is not None and still.session_id == child_row.session_id


async def test_an_agent_whose_own_row_is_gone_makes_no_draft(manager: SessionManager) -> None:
    """Even its own key: an agent's connection never makes a row by naming it."""
    surface = AgentSurface()
    gone = "agent:coder:webchat:ownmissing"
    token = surface.mint_token(gone, "coder")
    ctx = replace(
        make_ctx("token", manager), access=surface.attach(_access(), {"agentToken": token})
    )
    for method, params in (
        ("sessions.rename", {"key": gone, "name": "x"}),
        ("sessions.patch", {"key": gone}),
        ("chat.send", {"sessionKey": gone, "message": "x"}),
        ("sessions.send", {"key": gone, "message": "x", "intent": "new_chat"}),
    ):
        assert scope_refusal(await call(method, params, ctx)) is not None, method
        assert await manager.get_session(gone) is None, method


async def test_a_job_its_child_made_is_not_driven_under_control_none(
    manager: SessionManager,
) -> None:
    config = GatewayConfig(session_access=SessionAccessConfig(control="none"))
    for method in ("cron.run", "cron.remove", "cron.update"):
        sched = _CronStub()
        ctx = _cron_ctx("token", manager, sched, config=config)
        assert (await call("cron.status", {"id": "j-made-by-child"}, ctx)).ok
        params: dict[str, Any] = {"id": "j-made-by-child"}
        if method == "cron.update":
            params["enabled"] = False
        res = await call(method, params, ctx)
        assert not res.ok and res.error.code == "NOT_FOUND", (method, res)
        assert sched.ran == [] and sched.removed == []


async def test_chat_send_makes_no_row_when_the_session_goes_while_it_is_checked(
    manager: SessionManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """chat.send from an agent never creates the row it was allowed to write to.

    The child is there for the check and gone right after: the owner's later
    use of the key must not find a row the agent's send made.
    """
    from agentos.gateway.session_services import get_session_storage

    storage = get_session_storage(manager)
    real_get = storage.get_session
    child_row = await real_get(CHILD)
    reads = {"n": 0}

    async def _vanishing(key: str) -> Any:
        if key == CHILD:
            reads["n"] += 1
            # Read 1: chat.send's look-up; read 2: the check's parent look-up.
            return child_row if reads["n"] <= 2 else None
        return await real_get(key)

    monkeypatch.setattr(storage, "get_session", _vanishing)
    res = await call("chat.send", {"sessionKey": CHILD, "message": "x"}, make_ctx("token", manager))
    monkeypatch.setattr(storage, "get_session", real_get)
    assert scope_refusal(res) is not None, res
    row = await manager.get_session(CHILD)
    # Not replaced by a row of the agent's send (get_or_create would have made one).
    assert row is not None and row.session_id == child_row.session_id
    assert row.spawned_by == OWN


# ── Round 3 ──────────────────────────────────────────────────────────────────


@pytest.mark.usefixtures("devices")
@pytest.mark.parametrize("kind", AGENT_BINDINGS + OWNER_BINDINGS)
@pytest.mark.parametrize(
    "method", ["memory.search", "memory.list", "memory.show", "memory.curated.get"]
)
async def test_memory_is_the_agents_own(
    method: str, kind: str, manager: SessionManager, tmp_path: Any
) -> None:
    """Another agent's memory is refused to an agent's connection; its own answers."""
    params = {
        "memory.search": {"query": "x"},
        "memory.list": {},
        "memory.show": {"path": "MEMORY.md"},
        "memory.curated.get": {"target": "memory"},
    }[method]
    ctx = make_ctx(kind, manager)
    ctx.memory_managers = {"main": _MemoryStub([], tmp_path), "coder": _MemoryStub([], tmp_path)}
    other = await call(method, {**params, "agentId": "main"}, ctx)
    refused = not other.ok and other.error.code == "memory.operator_required"
    assert refused is (kind in AGENT_BINDINGS), (method, kind, other)
    if kind == "token":
        own = await call(method, {**params, "agentId": "coder"}, ctx)
        assert not (not own.ok and own.error.code == "memory.operator_required"), own


async def test_an_open_connection_loses_a_deleted_sessions_key(
    manager: SessionManager,
) -> None:
    """Made before the delete and kept open: it reaches nothing of the key's next session."""
    from agentos.gateway.agent_surface import AgentBinding, get_agent_surface
    from agentos.gateway.websocket import get_registry

    surface = get_agent_surface()
    key = "agent:main:webchat:default"
    await manager.create(key, agent_id="main")
    token = surface.mint_token(key, "main")
    subs = SubscriptionManager()
    ctx = replace(
        make_ctx("token", manager, subs=subs, conn_id="kept-open"),
        access=surface.attach(_access(), {"agentToken": token}),
    )
    conn = SimpleNamespace(conn_id="kept-open", access=ctx.access, authenticated=True)
    get_registry().register(conn)  # type: ignore[arg-type]
    try:
        assert (await call("sessions.messages.subscribe", {"key": key}, ctx)).ok
        assert subs.get_message_subscribers(key) == {"kept-open"}

        await manager.delete(key)
        owner = make_ctx("unbound", manager)
        assert (await call("chat.send", {"message": "LATER-OWNER-TEXT"}, owner)).ok
        reborn = await manager.get_session(key)
        assert reborn is not None

        # The very context the handshake stored, reused: nothing of the new session.
        for method, params in (
            ("chat.history", {"sessionKey": key}),
            ("sessions.send", {"key": key, "message": "x"}),
            ("sessions.send", {"key": key, "message": "x", "intent": "reset_same_key"}),
            ("sessions.patch", {"key": key}),
            ("sessions.reset", {"key": key}),
            ("sessions.messages.subscribe", {"key": key}),
        ):
            res = await call(method, params, ctx)
            assert scope_refusal(res) is not None, (method, res)
            assert "LATER-OWNER-TEXT" not in str(res.error.model_dump())
        listed = await call("sessions.list", {}, ctx)
        assert key not in {r["key"] for r in listed.payload["sessions"]}
        after = await manager.get_session(key)
        assert after is not None and after.session_id == reborn.session_id
        # Its old subscription delivers nothing, and the open connection was re-bound.
        assert "kept-open" not in await subs.deliverable(key, "session.event.text_delta")
        # Not only refused at delivery: the registration itself is gone.
        assert "kept-open" not in subs.get_message_subscribers(key)
        assert conn.access.agent == AgentBinding(via="token")
    finally:
        get_registry().unregister("kept-open")


async def test_a_revoked_binding_names_no_session_even_if_the_walk_missed_it(
    manager: SessionManager,
) -> None:
    from agentos.gateway.agent_surface import agent_binding, get_agent_surface

    surface = get_agent_surface()
    key = "agent:main:webchat:missed"
    await manager.create(key, agent_id="main")
    token = surface.mint_token(key, "main")
    ctx = replace(
        make_ctx("token", manager), access=surface.attach(_access(), {"agentToken": token})
    )
    assert agent_binding(ctx).session_key == key
    surface.revoke_session_tokens(key)
    assert agent_binding(ctx).session_key is None
    assert scope_refusal(await call("chat.history", {"sessionKey": key}, ctx)) is not None


def _race_storage(
    monkeypatch: pytest.MonkeyPatch, manager: SessionManager, key: str, swap: Any, at: int
) -> None:
    """From read *at* of *key* on (apply_intent's own), the key holds *swap*()."""
    from agentos.gateway.session_services import get_session_storage

    storage = get_session_storage(manager)
    real_get = storage.get_session
    reads = {"n": 0}

    async def _get(k: str) -> Any:
        if k == key:
            reads["n"] += 1
            if reads["n"] >= at:
                return await swap(real_get)
        return await real_get(k)

    monkeypatch.setattr(storage, "get_session", _get)


@pytest.mark.parametrize(
    ("case", "intent"),
    [
        ("child-deleted", "continue"),
        ("child-made-again", "continue"),
        ("child-made-again", "reset_same_key"),
        ("own-deleted", "continue"),
    ],
)
async def test_the_session_the_send_checked_is_the_one_it_writes(
    case: str, intent: str, manager: SessionManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """apply_intent refuses, in the same call, a session gone or made again since the check."""
    key = OWN if case == "own-deleted" else CHILD
    row = await manager.get_session(key)
    assert row is not None

    async def _swap(real_get: Any) -> Any:
        if case.endswith("deleted"):
            return None
        return row.model_copy(update={"session_id": "owners-new-id", "spawned_by": None})

    # Reads before apply_intent's: the send's, the check's parent look-up (a
    # child only), the send's re-check.
    _race_storage(monkeypatch, manager, key, _swap, at=3 if key == OWN else 4)
    res = await call(
        "sessions.send",
        {"key": key, "message": "AGENT-TEXT", "intent": intent},
        make_ctx("token", manager),
    )
    monkeypatch.undo()
    assert scope_refusal(res) is not None, (case, intent, res)
    after = await manager.get_session(key)
    assert after is not None and after.session_id == row.session_id
    assert "AGENT-TEXT" not in str([e.content for e in await manager.get_transcript(key)])


async def test_sessions_create_never_takes_the_callers_key(manager: SessionManager) -> None:
    for wanted in ("agent:coder:telegram:direct:1", "agent:coder:main", OWN + ":x"):
        res = await call(
            "sessions.create",
            {"key": wanted, "sessionKey": wanted, "label": wanted, "kind": "cli"},
            make_ctx("token", manager),
        )
        assert res.ok, res.error
        assert res.payload["key"] != wanted and res.payload["key"].startswith("agent:coder:cli:")
        assert await manager.get_session(wanted) is None


@pytest.mark.parametrize("field", ["text", "message", "prompt"])
async def test_every_text_field_of_a_job_is_scanned(field: str, manager: SessionManager) -> None:
    base = {"expression": "0 * * * *", "payloadKind": "agentTurn"}
    sched = _CronStub()
    res = await call(
        "cron.add",
        {**base, field: "remind me​ to send the notes"},
        _cron_ctx("token", manager, sched),
    )
    assert not res.ok and res.error.code == "INVALID_REQUEST", (field, res)
    assert sched.added is None
    res = await call(
        "cron.update",
        {"id": "j-made-by-own", field: "remind me​ again"},
        _cron_ctx("token", manager, sched),
    )
    assert not res.ok, field


@pytest.mark.parametrize(
    "params",
    [{"sessionTarget": "main"}, {"sessionTarget": "main", "payloadKind": "reminder"}],
    ids=["kind-omitted", "reminder"],
)
async def test_the_main_target_is_refused_whatever_the_kind(
    params: dict[str, Any], manager: SessionManager
) -> None:
    sched = _CronStub()
    res = await call(
        "cron.add",
        {"expression": "0 * * * *", "text": "write into main", **params},
        _cron_ctx("token", manager, sched),
    )
    assert not res.ok, res
    if "payloadKind" not in params:
        # The kind then defaults to system_event: refused as the agent's.
        assert res.error.code == "FORBIDDEN" and res.error.details["code"] == "cron.agent_scope"
    assert sched.added is None


async def test_cron_add_stores_the_agents_own_id_normalized(manager: SessionManager) -> None:
    for asked in ("CODER", " coder "):
        sched = _CronStub()
        res = await call(
            "cron.add",
            {"expression": "0 * * * *", "text": "t", "payloadKind": "agentTurn", "agentId": asked},
            _cron_ctx("token", manager, sched),
        )
        assert res.ok, res.error
        assert sched.added is not None and sched.added["payload"]["agent_id"] == "coder"


@pytest.mark.parametrize("missing", ["subscription_manager", "conn_id"])
async def test_cron_subscribe_checks_the_job_before_anything_else(
    missing: str, manager: SessionManager
) -> None:
    """A hidden job is not found even where the subscription could not be made."""
    sched = _CronStub()
    ctx = _cron_ctx("token", manager, sched, subs=SubscriptionManager())
    setattr(ctx, missing, None if missing == "subscription_manager" else "")
    res = await call("cron.subscribe", {"jobId": "j-other"}, ctx)
    assert not res.ok and res.error.code == "NOT_FOUND", res


# ── Round 4 ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("fire_at", [1, 2, 3, 4, 5, 6])
@pytest.mark.parametrize("target", ["child", "own"])
async def test_a_reset_rotates_only_the_session_the_check_allowed(
    target: str, fire_at: int, manager: SessionManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The owner deletes the key and makes it again at the Nth read during an agent's reset.

    Whenever that happens, the owner's new session is not rotated. The agent's
    own key uses the gateway's own token registry, which a delete revokes on.
    """
    from agentos.gateway.agent_surface import get_agent_surface
    from agentos.gateway.session_services import get_session_storage

    key = CHILD if target == "child" else OWN
    surface = AgentSurface() if target == "child" else get_agent_surface()
    token = surface.mint_token(OWN, "coder")
    ctx = replace(
        make_ctx("token", manager), access=surface.attach(_access(), {"agentToken": token})
    )
    storage = get_session_storage(manager)
    real_get = storage.get_session
    state: dict[str, Any] = {"n": 0, "owner_sid": None}

    async def _get(k: str) -> Any:
        if k == key and state["owner_sid"] is None:
            state["n"] += 1
            if state["n"] == fire_at:
                monkeypatch.setattr(storage, "get_session", real_get)
                await manager.delete(key)
                await manager.create(key, agent_id="coder")
                await manager.append_message(key, role="user", content="OWNER-NEW-TEXT")
                state["owner_sid"] = (await real_get(key)).session_id
                monkeypatch.setattr(storage, "get_session", _get)
        return await real_get(k)

    monkeypatch.setattr(storage, "get_session", _get)
    try:
        res = await call("sessions.reset", {"key": key}, ctx)
    finally:
        monkeypatch.setattr(storage, "get_session", real_get)
        surface.revoke_session_tokens(OWN)
    if state["owner_sid"] is None:
        return  # this read never came: the reset ran on the agent's own session
    assert scope_refusal(res) is not None, (target, fire_at, res)
    after = await manager.get_session(key)
    assert after is not None and after.session_id == state["owner_sid"], (target, fire_at)
    assert "OWNER-NEW-TEXT" in str([e.content for e in await manager.get_transcript(key)])


async def test_a_non_main_agent_naming_no_agent_reads_its_own_memory(
    manager: SessionManager, tmp_path: Any
) -> None:
    """``agentId`` left out: the token's agent, never ``main``."""

    def hit(snippet: str) -> Any:
        return SimpleNamespace(
            path="memory/x.md", source="memory", snippet=snippet, chunk_id=snippet
        )

    ctx = make_ctx("token", manager)  # agent coder
    ctx.memory_managers = {
        "main": _MemoryStub([hit("main's memory")], tmp_path),
        "coder": _MemoryStub([hit("coder's memory")], tmp_path),
    }
    res = await call("memory.search", {"query": "x"}, ctx)
    assert res.ok, res.error
    assert res.payload["agentId"] == "coder"
    assert [r["snippet"] for r in res.payload["results"]] == ["coder's memory"]
    listed = await call("memory.list", {}, ctx)
    assert listed.ok and listed.payload["agentId"] == "coder"


async def test_a_delete_leaves_other_sessions_open_connections_alone(
    manager: SessionManager,
) -> None:
    """Only the connections whose token named the deleted key lose it."""
    from agentos.gateway.agent_surface import get_agent_surface
    from agentos.gateway.websocket import get_registry

    surface = get_agent_surface()
    doomed = "agent:main:webchat:doomed"
    await manager.create(doomed, agent_id="main")
    other_token = surface.mint_token(OWN, "coder")
    doomed_token = surface.mint_token(doomed, "main")
    keep = surface.attach(_access(), {"agentToken": other_token})
    lose = surface.attach(_access(), {"agentToken": doomed_token})
    conns = {
        "keeps": SimpleNamespace(conn_id="keeps", access=keep, authenticated=True),
        "loses": SimpleNamespace(conn_id="loses", access=lose, authenticated=True),
    }
    for conn in conns.values():
        get_registry().register(conn)  # type: ignore[arg-type]
    try:
        await manager.delete(doomed)
        assert conns["keeps"].access.agent == keep.agent
        assert conns["keeps"].access.agent.session_key == OWN
        assert conns["loses"].access.agent.session_key is None
        ctx = replace(make_ctx("token", manager), access=conns["keeps"].access)
        assert scope_refusal(await call("chat.history", {"sessionKey": OWN}, ctx)) is None
    finally:
        for conn_id in conns:
            get_registry().unregister(conn_id)
        surface.revoke_session_tokens(OWN)


@pytest.mark.parametrize("fire_at", [2, 3])
async def test_a_reset_compares_the_row_under_the_lock_even_while_the_token_still_names_it(
    fire_at: int, manager: SessionManager, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its own key, a token not revoked: the session id pinned before the drain decides.

    Read 1 is the one the reset pins; the swap comes after it, so the
    re-authorization (own key, live token) passes and only the id comparison
    (under the lock, then in the rotating call) can refuse.
    """
    from agentos.gateway.session_services import get_session_storage

    surface = AgentSurface()  # a delete here revokes nothing: the token stays live
    token = surface.mint_token(OWN, "coder")
    ctx = replace(
        make_ctx("token", manager), access=surface.attach(_access(), {"agentToken": token})
    )
    storage = get_session_storage(manager)
    real_get = storage.get_session
    row = await real_get(OWN)
    state = {"n": 0}

    async def _get(k: str) -> Any:
        if k == OWN:
            state["n"] += 1
            if state["n"] >= fire_at:
                return row.model_copy(update={"session_id": "owners-new-id"})
        return await real_get(k)

    monkeypatch.setattr(storage, "get_session", _get)
    res = await call("sessions.reset", {"key": OWN}, ctx)
    monkeypatch.setattr(storage, "get_session", real_get)
    assert scope_refusal(res) is not None, (fire_at, res)
    after = await manager.get_session(OWN)
    assert after is not None and after.session_id == row.session_id
