"""``channel.status``: sent when a channel's state changes, and only then (#4338)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.channels import manager as manager_mod
from agentos.channels.manager import CHANNEL_STATES, ChannelManager
from agentos.channels.types import ChannelHealth
from agentos.gateway import websocket as websocket_mod
from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import AgentBinding
from agentos.gateway.auth import AccessContext
from agentos.gateway.config import GatewayConfig
from agentos.gateway.rpc_channels import broadcast_channel_status
from agentos.gateway.websocket import ConnectionRegistry


class _Adapter:
    transport_name = "socket"

    def __init__(self) -> None:
        self.connected = True
        self.fail_with: Exception | None = None

    async def start(self) -> None:
        if self.fail_with is not None:
            raise self.fail_with

    async def stop(self) -> None:
        return None

    async def health_check(self) -> ChannelHealth:
        return ChannelHealth(connected=self.connected)


class _Sent:
    def __init__(self) -> None:
        self.events: list[tuple[str, str]] = []

    async def __call__(self, name: str, state: str) -> None:
        self.events.append((name, state))

    def take(self) -> list[tuple[str, str]]:
        events, self.events = self.events, []
        return events


@pytest.fixture
def idle_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    async def dispatch(**_kwargs: Any) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(manager_mod, "run_channel_dispatch", dispatch)


def _manager(adapters: dict[str, Any], sink: Any) -> ChannelManager:
    return ChannelManager(dict(adapters), None, None, _on_state_change=sink)


async def _drain() -> None:
    for _ in range(50):
        await asyncio.sleep(0)


@pytest.mark.usefixtures("idle_dispatch")
async def test_start_and_stop_are_announced_once_each() -> None:
    sent = _Sent()
    manager = _manager({"tg": _Adapter(), "dc": _Adapter()}, sent)
    try:
        await manager.start_all()
        await _drain()
        assert sorted(sent.take()) == [("dc", "connected"), ("tg", "connected")]

        # Nothing changed: reading the list announces nothing.
        for _ in range(3):
            await manager.runtime_status()
        await _drain()
        assert sent.take() == []

        await manager.stop_channel("tg")
        await manager.stop_channel("tg")
        await _drain()
        assert sent.take() == [("tg", "stopped")]
    finally:
        await manager.stop_all()


@pytest.mark.usefixtures("idle_dispatch")
async def test_a_restart_announces_its_outcome_only() -> None:
    sent = _Sent()
    adapter = _Adapter()
    manager = _manager({"tg": adapter}, sent)
    try:
        await manager.start_all()
        await _drain()
        sent.take()

        await manager.restart_channel("tg")
        await _drain()
        assert sent.take() == []  # connected before, connected after

        adapter.fail_with = RuntimeError("401 Unauthorized: token abc123")
        with pytest.raises(RuntimeError):
            await manager.restart_channel("tg")
        await _drain()
        assert sent.take() == [("tg", "terminal")]
    finally:
        await manager.stop_all()


@pytest.mark.usefixtures("idle_dispatch")
async def test_start_retries_with_backoff_announce_retrying_once() -> None:
    sent = _Sent()
    adapter = _Adapter()
    manager = _manager({"tg": adapter}, sent)
    delays: list[float] = []

    async def sleep(seconds: float) -> None:
        delays.append(seconds)
        await _drain()  # let every pending announcement out between two tries

    manager._sleep = sleep
    try:
        await manager.start_all()
        await _drain()
        sent.take()

        adapter.fail_with = ConnectionError("network down")
        assert await manager.restart_if_idle("tg") == "failed"
        await asyncio.wait_for(manager._tasks["tg"], timeout=5)
        await _drain()
        assert len(delays) == manager._start_retry_attempts
        assert sent.take() == [("tg", "retrying"), ("tg", "stuck")]

        adapter.fail_with = None
        assert await manager.restart_if_idle("tg") == "restarted"
        await _drain()
        assert sent.take() == [("tg", "connected")]
    finally:
        await manager.stop_all()


async def test_a_failing_dispatch_loop_announces_retrying_not_each_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts = 0

    async def dispatch(**_kwargs: Any) -> None:
        nonlocal attempts
        attempts += 1
        await _drain()
        raise ConnectionError("socket closed")

    monkeypatch.setattr(manager_mod, "run_channel_dispatch", dispatch)
    sent = _Sent()
    manager = _manager({"tg": _Adapter()}, sent)
    manager._retry_backoff_initial = 0
    manager._restart_delay_s = 3600  # hold it in the wait before the next cycle
    try:
        await manager.start_all()
        for _ in range(20):
            await _drain()
        assert attempts == manager._max_retries + 1
        assert sent.take() == [("tg", "connected"), ("tg", "retrying")]
    finally:
        await manager.stop_all()


@pytest.mark.usefixtures("idle_dispatch")
async def test_a_connection_the_adapter_lost_itself_is_announced_on_the_next_read() -> None:
    sent = _Sent()
    adapter = _Adapter()
    manager = _manager({"tg": adapter}, sent)
    try:
        await manager.start_all()
        await _drain()
        sent.take()

        adapter.connected = False
        for _ in range(3):
            await manager.runtime_status()
            await _drain()
        assert sent.take() == [("tg", "disconnected")]

        adapter.connected = True
        await manager.runtime_status()
        await _drain()
        assert sent.take() == [("tg", "connected")]
    finally:
        await manager.stop_all()


@pytest.mark.usefixtures("idle_dispatch")
async def test_a_failing_or_hanging_listener_does_not_touch_the_channel(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def broken(_name: str, _state: str) -> None:
        raise RuntimeError("broadcast failed")

    manager = _manager({"tg": _Adapter()}, broken)
    try:
        assert await manager.start_all() == {"tg": True}
        await _drain()
        assert (await manager.runtime_status())["tg"]["state"] == "connected"
        await manager.restart_channel("tg")
        await manager.stop_channel("tg")
        await _drain()
        assert (await manager.runtime_status())["tg"]["state"] == "stopped"
    finally:
        await manager.stop_all()

    async def hangs(_name: str, _state: str) -> None:
        await asyncio.Event().wait()

    manager = _manager({"tg": _Adapter()}, hangs)
    assert await manager.start_all() == {"tg": True}
    await _drain()
    await manager.restart_channel("tg")
    assert (await manager.runtime_status())["tg"]["state"] == "connected"
    await manager.stop_all()
    await _drain()
    assert not [t for t in asyncio.all_tasks() if t.get_name() == "channels:announce-states"]


@pytest.mark.usefixtures("idle_dispatch")
async def test_gateway_shutdown_announces_nothing() -> None:
    sent = _Sent()
    manager = _manager({"tg": _Adapter()}, sent)
    await manager.start_all()
    await _drain()
    sent.take()
    await manager.stop_all()
    await _drain()
    assert sent.take() == []


class _Conn:
    def __init__(self, conn_id: str, access: AccessContext) -> None:
        self.conn_id = conn_id
        self.access = access
        self.frames: list[tuple[str, Any]] = []

    @property
    def authenticated(self) -> bool:
        return self.access.admitted

    async def send_event(self, event: str, payload: Any = None) -> None:
        self.frames.append((event, payload))


@pytest.mark.usefixtures("idle_dispatch")
async def test_only_control_connections_get_the_name_and_the_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def access(surface: ConnectionSurface, **kwargs: Any) -> AccessContext:
        return AccessContext(
            **{"surface": surface, "admitted": True, "credential_verified": True, **kwargs}
        )

    conns = {
        "operator": _Conn("operator", access(ConnectionSurface.CONTROL)),
        "console": _Conn(
            "console", access(ConnectionSurface.CONTROL, agent=AgentBinding(via="unbound"))
        ),
        "agent": _Conn(
            "agent",
            access(
                ConnectionSurface.CONTROL,
                agent=AgentBinding(via="token", session_key="agent:main:main", agent_id="main"),
            ),
        ),
        "channel": _Conn("channel", access(ConnectionSurface.CHANNEL)),
        "node": _Conn("node", access(ConnectionSurface.NODE)),
        "enroll": _Conn("enroll", access(ConnectionSurface.ENROLL)),
        "refused": _Conn("refused", access(ConnectionSurface.CONTROL, admitted=False)),
    }
    registry = ConnectionRegistry()
    for conn in conns.values():
        registry.register(conn)  # type: ignore[arg-type]
    monkeypatch.setattr(websocket_mod, "get_registry", lambda: registry)

    adapter = _Adapter()
    adapter.fail_with = RuntimeError("401 Unauthorized: token abc123")
    manager = _manager({"tg": adapter}, broadcast_channel_status)
    try:
        assert await manager.start_all() == {"tg": False}
        await _drain()
    finally:
        await manager.stop_all()

    frame = ("channel.status", {"name": "tg", "state": "terminal"})
    assert "terminal" in CHANNEL_STATES
    assert {name: conn.frames for name, conn in conns.items()} == {
        "operator": [frame],
        "console": [frame],
        "agent": [],
        "channel": [],
        "node": [],
        "enroll": [],
        "refused": [],
    }


@pytest.mark.usefixtures("idle_dispatch")
async def test_the_gateway_wires_its_channels_to_the_broadcast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.gateway import boot

    class TurnRunner:
        def __init__(self, **_kwargs: Any) -> None:
            pass

        def set_session_lock_provider(self, _provider: Any) -> None:
            pass

    async def build_services(config: Any, **_kwargs: Any) -> Any:
        async def close() -> None:
            return None

        return SimpleNamespace(
            provider_selector=object(),
            tool_registry=object(),
            session_manager=object(),
            skill_loader=object(),
            usage_tracker=object(),
            config=config,
            memory_sync_managers={},
            model_catalog=None,
            memory_retrievers={},
            turn_capture_services={},
            cron_scheduler=None,
            task_runtime=None,
            agent_registry=None,
            memory_managers={},
            memory_stores={},
            _turn_runner_ref=[],
            close=close,
        )

    monkeypatch.setattr("agentos.engine.runtime.TurnRunner", TurnRunner)
    monkeypatch.setattr(boot, "build_services", build_services)
    monkeypatch.setattr(boot, "_setup_file_logging", lambda config: None)
    monkeypatch.setattr(boot, "emit_skill_filter_banner", lambda config: None)
    monkeypatch.setattr("agentos.gateway.pidlock.GatewayPidLock.acquire", lambda self: None)
    monkeypatch.setattr("agentos.gateway.pidlock.GatewayPidLock.release", lambda self: None)
    monkeypatch.setattr(
        "agentos.gateway.plugin_runtime.plugin_channels",
        lambda _registry: {"plugin.demo.inbox": _Adapter()},
    )
    registry = websocket_mod.get_registry()
    conn = _Conn(
        "watcher",
        AccessContext(surface=ConnectionSurface.CONTROL, admitted=True, credential_verified=True),
    )
    config = GatewayConfig(
        state_dir=str(tmp_path / "state"),
        workspace_dir=str(tmp_path / "workspace"),
        control_ui={"enabled": False},
        channels={"channels": []},
    )
    registry.register(conn)  # type: ignore[arg-type]
    try:
        server = await boot.start_gateway_server(config=config, run=False)
        try:
            await _drain()
            sent = [frame for frame in conn.frames if frame[0] == "channel.status"]
        finally:
            registry.unregister(conn.conn_id)
            await server.close()
    finally:
        registry.unregister(conn.conn_id)
    assert sent == [("channel.status", {"name": "plugin.demo.inbox", "state": "connected"})]
