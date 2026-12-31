"""Discord's close codes and a link that is down (#4338), against a local gateway."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from websockets.asyncio.server import ServerConnection, serve

from agentos.channels import discord as discord_mod
from agentos.channels import manager as manager_mod
from agentos.channels.discord import DiscordChannel, DiscordChannelConfig
from agentos.channels.manager import ChannelManager
from agentos.gateway.maintenance import GatewayMaintenance

_RETRIES = 3


class _Discord:
    """A gateway that answers each connection as its script says.

    A step is a close code sent instead of READY or RESUMED, or ``"ready"``:
    the connection opens and stays until ``drop``. After the script the last
    step repeats.
    """

    def __init__(self, *script: int | str) -> None:
        self.script = list(script)
        self.logins: list[dict[str, Any]] = []
        self.socket: ServerConnection | None = None
        self.url = ""

    async def handle(self, ws: ServerConnection) -> None:
        await ws.send(json.dumps({"op": 10, "d": {"heartbeat_interval": 60_000}}))
        login = json.loads(await ws.recv())
        self.logins.append(login)
        step = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        if isinstance(step, int):
            await ws.close(step, "closed by Discord")
            return
        ready = {
            "session_id": "session",
            "resume_gateway_url": self.url,
            "user": {"id": "bot", "username": "bot"},
        }
        if login["op"] == 6:
            await ws.send(json.dumps({"op": 0, "s": 2, "t": "RESUMED", "d": {}}))
        else:
            await ws.send(json.dumps({"op": 0, "s": 1, "t": "READY", "d": ready}))
        self.socket = ws
        await ws.wait_closed()

    async def drop(self, code: int) -> None:
        await _until(lambda: self.socket is not None)
        socket, self.socket = self.socket, None
        assert socket is not None
        await socket.close(code, "closed by Discord")


async def _until(done: Any) -> None:
    async with asyncio.timeout(10):
        while not done():
            await asyncio.sleep(0.001)


@asynccontextmanager
async def _running(
    monkeypatch: pytest.MonkeyPatch, *script: int | str
) -> AsyncIterator[tuple[_Discord, DiscordChannel, ChannelManager, list[str]]]:
    async def dispatch(**_kwargs: Any) -> None:
        await asyncio.Event().wait()

    states: list[str] = []

    async def announced(_name: str, state: str) -> None:
        states.append(state)

    monkeypatch.setattr(manager_mod, "run_channel_dispatch", dispatch)
    monkeypatch.setattr(manager_mod, "_ADAPTER_REPORT_HOLD_S", 0.001)
    gateway = _Discord(*script)
    async with serve(gateway.handle, "127.0.0.1", 0) as server:
        port = next(iter(server.sockets)).getsockname()[1]
        gateway.url = f"ws://127.0.0.1:{port}"
        channel = DiscordChannel(
            DiscordChannelConfig(
                token="token",
                gateway_url=gateway.url,
                reconnect_max_retries=_RETRIES,
                reconnect_base_delay_s=0.001,
            )
        )

        async def nothing() -> None:
            return None

        channel.register_native_slash_commands = nothing  # type: ignore[method-assign]
        manager = ChannelManager({"dc": channel}, None, None, _on_state_change=announced)
        manager._start_retry_attempts = 0
        try:
            await manager.start_all()
            yield gateway, channel, manager, states
        finally:
            await manager.stop_all()


async def _row(manager: ChannelManager) -> dict[str, Any]:
    return (await manager.runtime_status())["dc"]


@pytest.mark.parametrize("code", [4004, 4010, 4011, 4012, 4013, 4014])
async def test_a_permanent_close_code_stops_the_channel(
    monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    async with _running(monkeypatch, "ready", code) as (gateway, channel, manager, states):
        # An ordinary drop, answered with the permanent code after the login.
        await gateway.drop(4000)
        await _until(lambda: channel._dispatch_task.done())

        assert len(gateway.logins) == 2
        row = await _row(manager)
        assert (row["state"], row["connected"], row["reconnecting"]) == ("terminal", False, False)
        assert str(code) in row["terminal_reason"]
        await _until(lambda: states[-1:] == ["terminal"])

        maintenance = GatewayMaintenance(channel_manager_ref=lambda: manager)
        report = await maintenance.sweep()
        assert (report.states, report.restarted) == ({"dc": "terminal"}, [])
        assert len(gateway.logins) == 2

        # Fixed by the operator, a restart is the way back.
        gateway.script = ["ready"]
        await manager.restart_channel("dc")
        row = await _row(manager)
        assert (row["state"], row["terminal_reason"]) == ("connected", None)


async def test_a_permanent_close_code_on_an_open_connection_does_not_reconnect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _running(monkeypatch, "ready") as (gateway, channel, manager, _states):
        await gateway.drop(4004)
        await _until(lambda: channel._dispatch_task.done())
        assert len(gateway.logins) == 1
        assert (await _row(manager))["state"] == "terminal"


@pytest.mark.parametrize("code", [4004, 4014])
async def test_a_permanent_close_code_at_start_is_terminal(
    monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    async with _running(monkeypatch, code) as (gateway, _channel, manager, _states):
        row = await _row(manager)
        assert row["state"] == "terminal"
        assert str(code) in row["terminal_reason"]
        assert await manager.restart_if_idle("dc") == "terminal"
        assert len(gateway.logins) == 1


async def test_logins_that_never_become_ready_run_out(monkeypatch: pytest.MonkeyPatch) -> None:
    async with _running(monkeypatch, "ready", 4000) as (gateway, channel, manager, _states):
        await gateway.drop(4000)
        await _until(lambda: channel._dispatch_task.done())
        assert len(gateway.logins) == 1 + _RETRIES
        row = await _row(manager)
        assert (row["state"], row["reconnecting"]) == ("disconnected", False)


async def test_ready_resets_the_failure_count(monkeypatch: pytest.MonkeyPatch) -> None:
    script = ("ready", 4000, 4000, "ready", 4000, 4000, "ready")
    async with _running(monkeypatch, *script) as (gateway, channel, manager, _states):
        for logins in (4, 7):
            await gateway.drop(4000)
            await _until(lambda n=logins: len(gateway.logins) == n and channel.is_connected())
        assert (await _row(manager))["state"] == "connected"


@pytest.mark.parametrize("code", [4007, 4009])
async def test_a_session_discord_dropped_is_not_resumed(
    monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    async with _running(monkeypatch, "ready") as (gateway, channel, _manager, _states):
        channel._state.sequence = 1
        await gateway.drop(4000)
        await _until(lambda: gateway.socket is not None)
        await gateway.drop(code)
        await _until(lambda: len(gateway.logins) == 3)
        assert [login["op"] for login in gateway.logins] == [2, 6, 2]


async def test_a_link_that_is_down_reads_disconnected_and_is_left_to_reconnect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _running(monkeypatch, "ready") as (gateway, channel, manager, states):
        await _until(lambda: states == ["connected"])
        connect = channel._connect_ws
        tries: asyncio.Queue[None] = asyncio.Queue()
        network = asyncio.Event()

        async def flaky(url: str) -> Any:
            tries.put_nowait(None)
            if tries.qsize() == 1:
                raise OSError("no network")
            await network.wait()
            return await connect(url)

        channel._connect_ws = flaky  # type: ignore[method-assign]
        await gateway.drop(4000)
        await _until(lambda: tries.qsize() == 2)

        row = await _row(manager)
        assert (row["state"], row["reconnecting"]) == ("disconnected", True)
        await _until(lambda: states == ["connected", "disconnected"])
        report = await GatewayMaintenance(channel_manager_ref=lambda: manager).sweep()
        assert report.skipped == {"dc": "reconnecting"}

        network.set()
        await _until(channel.is_connected)
        assert (await _row(manager))["reconnecting"] is False
        await _until(lambda: states == ["connected", "disconnected", "connected"])


async def test_dispatch_waits_for_a_reconnect_the_heartbeat_started(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _running(monkeypatch, "ready") as (gateway, channel, _manager, _states):
        # An event is still being handled while the heartbeat replaces the socket.
        await _until(lambda: gateway.socket is not None)
        handling, finish = asyncio.Event(), asyncio.Event()

        async def slow(_event: str | None, _data: dict[str, Any]) -> None:
            handling.set()
            await finish.wait()

        connect, network, connecting = channel._connect_ws, asyncio.Event(), asyncio.Event()

        async def waits(url: str) -> Any:
            connecting.set()
            await network.wait()
            return await connect(url)

        channel._handle_dispatch, handle = slow, channel._handle_dispatch  # type: ignore
        channel._connect_ws = waits  # type: ignore[method-assign]
        assert gateway.socket is not None
        await gateway.socket.send(json.dumps({"op": 0, "s": 5, "t": "ANY", "d": {}}))
        await handling.wait()
        channel._handle_dispatch = handle  # type: ignore[method-assign]
        channel._heartbeat_task = asyncio.create_task(channel._reconnect())
        await connecting.wait()
        finish.set()
        for _ in range(5):
            await asyncio.sleep(0)
        network.set()
        await _until(lambda: len(gateway.logins) == 2 and not channel._awaiting_ready)
        assert channel.is_connected()


async def test_a_reconnect_that_works_at_once_is_not_shown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with _running(monkeypatch, "ready") as (gateway, channel, _manager, states):
        await _until(lambda: states == ["connected"])
        reports: list[bool] = []
        channel.on_connection_change = lambda: reports.append(channel.is_connected())
        await gateway.drop(4000)
        await _until(lambda: gateway.socket is not None and channel._reconnect_generation == 1)
        assert reports == []
        assert channel.is_connected()


def test_the_permanent_codes_are_the_documented_ones() -> None:
    assert set(discord_mod._PERMANENT_CLOSE_CODES) == {4004, 4010, 4011, 4012, 4013, 4014}
