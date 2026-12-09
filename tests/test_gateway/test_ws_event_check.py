"""A connection checks every event name it sends against the event registry.

``AGENTOS_RPC_CONTRACT`` decides what an unregistered name does: nothing
(``off``), a log line and the event still sent (``observe``), or
``UnregisteredEventError`` and nothing sent (``strict``).
"""

from __future__ import annotations

import ast
import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import structlog
from starlette.websockets import WebSocketState

from agentos.gateway import config_watcher, setup_proposals
from agentos.gateway import websocket as websocket_mod
from agentos.gateway.access import ConnectionSurface
from agentos.gateway.auth import AccessContext
from agentos.gateway.config import GatewayConfig
from agentos.gateway.contract import events
from agentos.gateway.contract.enforce import CONTRACT_ENV
from agentos.gateway.contract.events import UnregisteredEventError
from agentos.gateway.event_bridge import EventBridge
from agentos.gateway.rpc import get_dispatcher
from agentos.gateway.rpc.registry import RpcContext, RpcRegistry
from agentos.gateway.rpc_sessions import _emit_to_subscribers
from agentos.gateway.session_streams import get_session_streams
from agentos.gateway.websocket import (
    ConnectionRegistry,
    SubscriptionManager,
    WsConnection,
    _build_features,
    _end_device_connection,
    get_registry,
    post_to_device_session,
)

SRC = Path(events.__file__).resolve().parents[2]


class _Ws:
    client_state = WebSocketState.CONNECTED

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.closed_with: int | None = None

    async def send_text(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    async def close(self, code: int = 1000, reason: str = "") -> None:
        self.closed_with = code


async def _sent(conn: WsConnection, ws: _Ws, queued: bool) -> list[str]:
    if queued:
        await conn.flush()
        await conn._stop_writer()  # noqa: SLF001
    return [frame["event"] for frame in ws.sent]


def _conn(queued: bool) -> tuple[WsConnection, _Ws]:
    ws = _Ws()
    conn = WsConnection(conn_id="c", ws=ws)  # type: ignore[arg-type]
    if queued:
        conn._start_writer(maxsize=64, enabled=True, max_buffered_bytes=1 << 20)  # noqa: SLF001
    return conn, ws


@pytest.fixture(autouse=True)
def _fresh_reports(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(events, "_reported", set())


@pytest.mark.parametrize("queued", [True, False], ids=["writer-queue", "direct"])
async def test_strict_refuses_an_unregistered_event(
    monkeypatch: pytest.MonkeyPatch, queued: bool
) -> None:
    monkeypatch.setenv(CONTRACT_ENV, "strict")
    conn, ws = _conn(queued)
    await conn.send_event("sessions.changed", {})
    with pytest.raises(UnregisteredEventError, match="'not.registered'"):
        await conn.send_event("not.registered", {"secret": "s3cr3t"})
    if queued:
        with pytest.raises(UnregisteredEventError):
            conn.post_event("not.registered", {})
    await conn.send_event("health", {})
    assert await _sent(conn, ws, queued) == ["sessions.changed", "health"]
    # A refused frame takes no seq: the client sees no gap.
    assert [frame["seq"] for frame in ws.sent] == [1, 2]
    expected = ["not.registered", "not.registered"] if queued else ["not.registered"]
    assert events.take_rejected() == expected


@pytest.mark.parametrize("queued", [True, False], ids=["writer-queue", "direct"])
async def test_observe_sends_it_and_logs_the_name_once(
    monkeypatch: pytest.MonkeyPatch, queued: bool
) -> None:
    monkeypatch.setenv(CONTRACT_ENV, "observe")
    conn, ws = _conn(queued)
    with structlog.testing.capture_logs() as logs:
        await conn.send_event("not.registered", {"secret": "s3cr3t"})
        await conn.send_event("not.registered", {"secret": "s3cr3t"})
        await conn.send_event("sessions.changed", {})
        sent = await _sent(conn, ws, queued)
    assert sent == ["not.registered", "not.registered", "sessions.changed"]
    unregistered = [entry for entry in logs if entry["event"] == "gateway.event_unregistered"]
    assert unregistered == [
        {
            "event": "gateway.event_unregistered",
            "event_name": "not.registered",
            "log_level": "warning",
        }
    ]
    assert "s3cr3t" not in repr(logs)


@pytest.mark.parametrize("queued", [True, False], ids=["writer-queue", "direct"])
async def test_off_sends_it_without_a_word(monkeypatch: pytest.MonkeyPatch, queued: bool) -> None:
    monkeypatch.setenv(CONTRACT_ENV, "off")
    conn, ws = _conn(queued)
    with structlog.testing.capture_logs() as logs:
        await conn.send_event("not.registered", {})
        sent = await _sent(conn, ws, queued)
    assert sent == ["not.registered"]
    assert [entry for entry in logs if entry["event"] == "gateway.event_unregistered"] == []


async def test_a_broadcast_of_an_unregistered_event_reaches_nobody_under_strict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(CONTRACT_ENV, "strict")
    ws = _Ws()
    conn = WsConnection(
        conn_id="c",
        ws=ws,  # type: ignore[arg-type]
        access=AccessContext(
            surface=ConnectionSurface.CONTROL, admitted=True, credential_verified=True
        ),
    )
    registry = ConnectionRegistry()
    registry.register(conn)
    await registry.broadcast("not.registered", {})  # swallowed by the broadcast ...
    await registry.broadcast("sessions.changed", {})
    await asyncio.sleep(0)
    assert [frame["event"] for frame in ws.sent] == ["sessions.changed"]
    # ... but kept, so the suite's conftest fails the test that sent it.
    assert events.take_rejected() == ["not.registered"]


@pytest.mark.parametrize("mode", ["strict", "observe", "off"])
async def test_a_fan_out_to_nobody_still_checks_the_name(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    # Most emitters run in tests with no connection open: the name is checked
    # before the fan-out, and a fan-out never raises.
    monkeypatch.setenv(CONTRACT_ENV, mode)
    registry = ConnectionRegistry()
    await registry.broadcast("not.registered", {})
    await registry.broadcast_control("not.registered", {})
    assert post_to_device_session("no-session", "not.registered", {}) == 0
    expected = ["not.registered"] * 3 if mode == "strict" else []
    assert events.take_rejected() == expected


def test_hello_ok_advertises_the_registry() -> None:
    features = _build_features(RpcRegistry())
    assert features.events == events.event_names()
    assert _build_features(RpcRegistry(), enroll_only=True).events == []


def test_every_event_frame_is_built_where_the_name_is_checked() -> None:
    # ``make_event`` is the only builder of an EventFrame, and only
    # ``websocket._new_event`` calls it (after ``check_event``): a frame built
    # anywhere else would skip the check.
    callers = []
    for file in sorted(SRC.rglob("*.py")):
        path = file.relative_to(SRC).as_posix()
        if path.startswith("skills/bundled/"):
            continue
        tree = ast.parse(file.read_text(encoding="utf-8"))
        for function in ast.walk(tree):
            if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            for node in ast.walk(function):
                if not isinstance(node, ast.Call):
                    continue
                func = node.func
                name = func.id if isinstance(func, ast.Name) else getattr(func, "attr", "")
                if name in ("make_event", "EventFrame"):
                    callers.append(f"{path}:{function.name}:{name}")
    assert sorted(set(callers)) == [
        "gateway/protocol.py:make_event:EventFrame",
        "gateway/websocket.py:_new_event:make_event",
    ]


def _wrappers() -> list[Any]:
    """Every fan-out outside ``websocket.py`` that may find no one to send to."""

    ctx = SimpleNamespace(session_manager=None, subscription_manager=None)
    bridge_with_subs = EventBridge(SubscriptionManager(), ConnectionRegistry())
    return [
        lambda name: EventBridge(None, None).emit("agent:main:w", name, {}),
        lambda name: bridge_with_subs.emit("agent:main:w", name, {}),
        lambda name: _emit_to_subscribers(ctx, "agent:main:w", name, {}),  # type: ignore[arg-type]
        lambda name: config_watcher.broadcast_to_control(name, {}),
        lambda name: setup_proposals.broadcast_to_operators(name, {}),
    ]


@pytest.mark.parametrize("mode", ["strict", "observe", "off"])
async def test_a_wrapper_with_no_subscriber_still_checks_the_name(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setenv(CONTRACT_ENV, mode)
    wrappers = _wrappers()
    for wrapper in wrappers:
        await wrapper("not.registered")
    expected = ["not.registered"] * len(wrappers) if mode == "strict" else []
    assert events.take_rejected() == expected


async def test_a_refused_name_is_not_recorded_for_replay(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(CONTRACT_ENV, "strict")
    key = "agent:main:refused-replay"
    ctx = SimpleNamespace(session_manager=None, subscription_manager=SubscriptionManager())
    await EventBridge(SubscriptionManager(), ConnectionRegistry()).emit(
        key, "session.event.not_a_kind", {}
    )
    await _emit_to_subscribers(ctx, key, "session.event.not_a_kind", {})  # type: ignore[arg-type]
    assert get_session_streams().current_seq(key) == 0
    assert events.take_rejected() == ["session.event.not_a_kind"] * 2


class _ReplayConn:
    def __init__(self, conn_id: str) -> None:
        self.conn_id = conn_id
        self.events: list[str] = []

    async def send_event(self, event: str, payload: Any = None, meta: Any = None) -> None:
        events.check_event(event)
        self.events.append(event)


async def test_resubscribe_after_a_refused_name_does_not_fail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(CONTRACT_ENV, "strict")
    key = "agent:main:refused-resubscribe"
    subs = SubscriptionManager()
    bridge = EventBridge(subs, get_registry())
    await bridge.emit(key, "session.event.not_a_kind", {})
    await bridge.emit(key, "session.event.text_delta", {"text": "a"})
    assert events.take_rejected() == ["session.event.not_a_kind"]

    conn = _ReplayConn("refused-resubscribe-conn")
    get_registry().register(conn)  # type: ignore[arg-type]
    try:
        ctx = RpcContext(conn_id=conn.conn_id, config=GatewayConfig(), subscription_manager=subs)
        res = await get_dispatcher().dispatch(
            "r1", "sessions.messages.subscribe", {"key": key, "since_stream_seq": 0}, ctx
        )
    finally:
        get_registry().unregister(conn.conn_id)
    assert res.ok is True
    assert res.payload is not None
    assert res.payload["replayed_count"] == 1
    assert conn.events == ["session.event.text_delta"]


def test_strict_keeps_a_bounded_number_of_refused_names(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(CONTRACT_ENV, "strict")
    for index in range(events.MAX_REJECTED + 5):
        assert events.fan_out_allowed(f"not.registered.{index}") is False
    assert len(events.take_rejected()) == events.MAX_REJECTED


def test_strict_names_a_registry_that_cannot_be_built(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(CONTRACT_ENV, "strict")

    def _broken(event: str) -> bool:
        raise ImportError("no module named 'agentos.engine.types'")

    monkeypatch.setattr(events, "is_registered", _broken)
    with pytest.raises(UnregisteredEventError, match="registry cannot be built.*ImportError"):
        events.check_event("sessions.changed")
    # A fan-out drops it like a refused name, and the suite's conftest sees it.
    assert events.fan_out_allowed("sessions.changed") is False
    assert events.take_rejected() == ["sessions.changed", "sessions.changed"]


async def test_unset_mode_never_consults_the_registry(monkeypatch: pytest.MonkeyPatch) -> None:
    # Unset is ``off``: each send costs one mode read, as before the registry.
    monkeypatch.delenv(CONTRACT_ENV, raising=False)

    def _consulted(event: str) -> bool:
        raise AssertionError(f"registry consulted for {event!r}")

    monkeypatch.setattr(events, "is_registered", _consulted)
    for wrapper in _wrappers():
        await wrapper("not.registered")
    conn, ws = _conn(queued=False)
    await conn.send_event("not.registered", {})
    assert [frame["event"] for frame in ws.sent] == ["not.registered"]


@pytest.mark.parametrize("mode", ["strict", "off"])
async def test_a_cut_off_stands_when_the_last_event_cannot_be_queued(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setenv(CONTRACT_ENV, mode)
    conn, ws = _conn(queued=True)
    if mode == "off":

        def _raise(*_args: Any) -> None:
            raise RuntimeError("frame build failed")

        monkeypatch.setattr(conn, "_event_frame", _raise)
    with structlog.testing.capture_logs() as logs:
        # True: the writer is live, so the closer must not send it beside it.
        assert conn.cut_off(("not.registered", {})) is True
    assert conn._cut_off is True  # noqa: SLF001
    failed = [entry for entry in logs if entry["event"] == "gateway.ws_cut_off_last_failed"]
    assert len(failed) == 1 and failed[0]["exc_info"] is True
    events.take_rejected()
    await conn._stop_writer()  # noqa: SLF001
    assert ws.sent == []


@pytest.mark.parametrize("mode", ["strict", "off"])
async def test_a_settled_device_with_a_live_writer_is_closed_without_a_direct_send(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    # Queueing the alert fails on a connection whose writer runs: the closer
    # must not send it directly beside the writer, only close the socket.
    monkeypatch.setenv(CONTRACT_ENV, mode)
    alert = {"reason": "tampered"}
    registry = SimpleNamespace(
        state=lambda: "tampered", take_alert=lambda: alert, standing=lambda _id: None
    )
    monkeypatch.setattr("agentos.gateway.devices.get_device_registry", lambda: registry)
    conn, ws = _conn(queued=True)
    conn.access = AccessContext(
        surface=ConnectionSurface.CONTROL,
        admitted=True,
        credential_verified=True,
        operator_via="device",
        device_id="d1",
    )

    def _raise(*_args: Any) -> None:
        raise RuntimeError("frame build failed")

    monkeypatch.setattr(conn, "_event_frame", _raise)
    get_registry().register(conn)
    try:
        websocket_mod.settle_devices()
        await asyncio.gather(*list(websocket_mod._device_tasks))  # noqa: SLF001
    finally:
        get_registry().unregister(conn.conn_id)
    assert ws.sent == []
    assert ws.closed_with is not None
    events.take_rejected()


@pytest.mark.parametrize("mode", ["strict", "off"])
async def test_a_cut_off_connection_is_closed_when_the_last_send_raises(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setenv(CONTRACT_ENV, mode)
    conn, ws = _conn(queued=False)
    conn.cut_off()
    if mode == "off":

        async def _raise(_raw: str) -> None:
            raise RuntimeError("peer gone")

        monkeypatch.setattr(ws, "send_text", _raise)
    with pytest.raises((UnregisteredEventError, RuntimeError)):
        await _end_device_connection(conn, "device revoked", ("not.registered", {}))
    assert ws.closed_with is not None
    assert ws.sent == []
    events.take_rejected()
