"""A console that connects after the paired-devices alert was raised still learns of it.

``trading.integrity.alert`` is taken from the registry the first time the
gateway notices the failed check. With no console connected at that moment it
reaches nobody, so while the registry stays tampered each console is told once,
when its handshake completes.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import websockets

from agentos.gateway import websocket as websocket_mod
from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import AgentBinding
from agentos.gateway.auth import AccessContext
from agentos.gateway.devices import DEVICES_FILENAME, DeviceRegistry
from tests.test_gateway.test_devices import (  # noqa: F401
    _REMOTE,
    _connect,
    _gateway,
    _Key,
    _signer,
    _Vault,
    paired,
)
from tests.test_gateway.test_devices_tamper import (  # noqa: F401
    _console,
    _device_conn,
    _forge,
    _reboot_locked,
    _settled,
    _sock,
    _ws_conn,
    connections,
)

_ALERT = "trading.integrity.alert"


def _tamper_unseen(registry: DeviceRegistry, path: Path) -> None:
    """The check fails, and the gateway acts on it, with no connection to tell."""
    _forge(path)
    vault = _reboot_locked(registry, path)
    vault.unlocked = True
    websocket_mod.settle_devices()
    assert registry.state() == "tampered"
    # The first notice is spent: nothing is left to take.
    assert registry.take_alert() is None


async def _events_until_reply(ws: Any) -> list[dict[str, Any]]:
    """Every event this socket was sent before the answer to a call it makes now.

    The handshake queues what it has for a connection before it reads the
    connection's first call, so this needs no wait to prove an event absent.
    """
    await ws.send(json.dumps({"type": "req", "id": "probe", "method": "health", "params": {}}))
    events = []
    while True:
        frame = json.loads(await ws.recv())
        if frame.get("type") == "res" and frame.get("id") == "probe":
            return events
        if frame.get("type") == "event" and frame.get("event") != "tick":
            events.append(frame)


def _names(events: list[dict[str, Any]]) -> list[str]:
    return [frame["event"] for frame in events]


async def test_a_console_that_connects_after_the_alert_was_raised_is_told(
    paired: Any,  # noqa: F811
    tmp_path: Path,
) -> None:
    registry, _key, _device, _vault = paired
    _tamper_unseen(registry, tmp_path / "wallets" / "devices.json")
    async with _gateway() as (host, _app):
        async with websockets.connect(f"ws://{host}/ws") as console:
            _challenge, hello = await _connect(console)
            assert hello["type"] == "hello-ok"
            heard = await _events_until_reply(console)
            assert _names(heard) == [_ALERT]
            # The same payload the first notice carries, and nothing more.
            assert heard[0]["payload"] == {
                "kind": "devices",
                "id": DEVICES_FILENAME,
                "verdict": "mismatch",
                "wallet": None,
                "message": heard[0]["payload"]["message"],
            }
            assert "pair the devices again" in heard[0]["payload"]["message"]

            # A second console is told as well; the first hears nothing again.
            async with websockets.connect(f"ws://{host}/ws") as second:
                await _connect(second)
                assert _names(await _events_until_reply(second)) == [_ALERT]
            assert await _events_until_reply(console) == []

        # One per connection: a console that comes back is told once more.
        async with websockets.connect(f"ws://{host}/ws") as back:
            await _connect(back)
            assert _names(await _events_until_reply(back)) == [_ALERT]
            assert await _events_until_reply(back) == []
    assert registry.state() == "tampered"


async def test_a_console_connected_when_the_check_fails_hears_the_alert_once(
    paired: Any,  # noqa: F811
    tmp_path: Path,
) -> None:
    """The first notice is a broadcast; the handshake that raised it adds no second one."""
    registry, _key, _device, _vault = paired
    path = tmp_path / "wallets" / "devices.json"
    _forge(path)
    vault = _reboot_locked(registry, path)
    async with _gateway() as (host, _app):
        async with websockets.connect(f"ws://{host}/ws") as console:
            await _connect(console)
            assert await _events_until_reply(console) == []

            vault.unlocked = True
            # This handshake is where the gateway notices: both are told, once.
            async with websockets.connect(f"ws://{host}/ws") as noticer:
                await _connect(noticer)
                assert _names(await _events_until_reply(noticer)) == [_ALERT]
                assert _names(await _events_until_reply(console)) == [_ALERT]

                # A later console gets its own, and the two above no other.
                async with websockets.connect(f"ws://{host}/ws") as later:
                    await _connect(later)
                    assert _names(await _events_until_reply(later)) == [_ALERT]
                assert await _events_until_reply(noticer) == []
                assert await _events_until_reply(console) == []


async def test_a_registry_that_stands_sends_a_new_console_nothing(
    paired: Any,  # noqa: F811
    tmp_path: Path,
) -> None:
    registry, _key, _device, _vault = paired
    path = tmp_path / "wallets" / "devices.json"
    assert registry.state() == "verified"
    async with _gateway() as (host, _app):
        async with websockets.connect(f"ws://{host}/ws") as console:
            await _connect(console)
            assert await _events_until_reply(console) == []

        # Unchecked since boot is not failed.
        _reboot_locked(registry, path)
        async with websockets.connect(f"ws://{host}/ws") as console:
            await _connect(console)
            assert await _events_until_reply(console) == []
    assert registry.state() == "provisional"


async def test_a_registry_that_stands_again_stops_telling_new_consoles(
    paired: Any,  # noqa: F811
    tmp_path: Path,
) -> None:
    """Only a gateway that starts over with a file that verifies leaves the state."""
    registry, _key, _device, _vault = paired
    path = tmp_path / "wallets" / "devices.json"
    sealed = path.read_text()
    _tamper_unseen(registry, path)
    async with _gateway() as (host, _app):
        async with websockets.connect(f"ws://{host}/ws") as console:
            await _connect(console)
            assert _names(await _events_until_reply(console)) == [_ALERT]

        path.write_text(sealed)
        registry.reset()
        registry.configure(path=path, seal_key=_Vault())
        assert registry.state() == "verified"
        async with websockets.connect(f"ws://{host}/ws") as console:
            await _connect(console)
            assert await _events_until_reply(console) == []


async def test_a_connection_from_another_machine_without_a_device_is_not_told(
    paired: Any,  # noqa: F811
    tmp_path: Path,
) -> None:
    """The token alone only allows pairing, and a tampered registry admits no device."""
    registry, key, device, _vault = paired
    _tamper_unseen(registry, tmp_path / "wallets" / "devices.json")
    async with _gateway() as (host, _app):
        for sign in (None, _signer(key, device.device_id), _signer(_Key(), device.device_id)):
            async with websockets.connect(f"ws://{host}/ws", additional_headers=_REMOTE) as ws:
                _challenge, hello = await _connect(ws, sign=sign)
                assert hello["type"] == "hello-ok", hello
                assert hello["auth"]["operator"]["proved"] is False
                assert await _events_until_reply(ws) == []


async def test_only_a_newcomer_the_alert_is_broadcast_to_is_told(
    paired: Any,  # noqa: F811
    connections: Any,  # noqa: F811
    tmp_path: Path,
) -> None:
    """The re-raise goes where the first notice goes, and to the newcomer alone."""
    registry, _key, device, _vault = paired
    _tamper_unseen(registry, tmp_path / "wallets" / "devices.json")
    bystander = connections(_console("bystander"))

    def access(**fields: Any) -> AccessContext:
        base = {"surface": ConnectionSurface.CONTROL, "admitted": True, **fields}
        return AccessContext(credential_verified=True, **base)

    untold = [
        connections(_ws_conn("agent-token", access(agent=AgentBinding(via="token")))),
        connections(_ws_conn("node", access(surface=ConnectionSurface.NODE))),
        connections(_ws_conn("channel", access(surface=ConnectionSurface.CHANNEL))),
        connections(_ws_conn("enroll", access(surface=ConnectionSurface.ENROLL))),
        connections(_ws_conn("unauthenticated", access(admitted=False))),
        # Proved while the registry stood, registered after it fell: it is ended.
        connections(_device_conn("device", device.device_id)),
        connections(_device_conn("passkey", device.device_id, "device_session")),
    ]
    for conn in untold:
        websocket_mod.settle_devices(conn)
    await _settled()
    for conn in untold:
        assert _sock(conn).events() == [], conn.conn_id
    for conn in untold[-2:]:
        assert _sock(conn).closed is not None, conn.conn_id

    told = [
        connections(_console("console")),
        connections(_console("remote", operator_via="remote")),
        # Its own proof stands; the device it also named is dropped.
        connections(_console("desktop", operator_via="desktop", device_id=device.device_id)),
        connections(_console("window", agent=AgentBinding(via="window"))),
    ]
    for conn in told:
        websocket_mod.settle_devices(conn)
    await _settled()
    for conn in told:
        assert _sock(conn).events() == [_ALERT], conn.conn_id
        assert _sock(conn).closed is None

    # Settling for any other reason tells nobody again.
    websocket_mod.settle_devices()
    await _settled()
    assert _sock(bystander).events() == []
    for conn in told:
        assert _sock(conn).events() == [_ALERT], conn.conn_id


async def test_a_console_without_a_writer_queue_is_told_too(
    paired: Any,  # noqa: F811
    connections: Any,  # noqa: F811
    tmp_path: Path,
) -> None:
    registry, _key, _device, _vault = paired
    _tamper_unseen(registry, tmp_path / "wallets" / "devices.json")
    console = _console("unqueued")
    await console._stop_writer()
    console._queue_enabled = False
    connections(console)
    websocket_mod.settle_devices(console)
    await _settled()
    assert _sock(console).events() == [_ALERT]
