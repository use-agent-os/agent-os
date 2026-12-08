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
from typing import Any

import pytest
import structlog
from starlette.websockets import WebSocketState

from agentos.gateway.access import ConnectionSurface
from agentos.gateway.auth import AccessContext
from agentos.gateway.contract import events
from agentos.gateway.contract.enforce import CONTRACT_ENV
from agentos.gateway.contract.events import UnregisteredEventError
from agentos.gateway.rpc.registry import RpcRegistry
from agentos.gateway.websocket import (
    ConnectionRegistry,
    WsConnection,
    _build_features,
    post_to_device_session,
)

SRC = Path(events.__file__).resolve().parents[2]


class _Ws:
    client_state = WebSocketState.CONNECTED

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    async def send_text(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    async def close(self, code: int = 1000, reason: str = "") -> None:
        return None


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
    assert await _sent(conn, ws, queued) == ["sessions.changed"]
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
