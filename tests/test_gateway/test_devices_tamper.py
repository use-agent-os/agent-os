"""A paired-devices registry found tampered ends what its devices already hold.

A registry loaded while the vault is locked is provisional: its devices are
admitted until the first check after an unlock verifies the seal. When that
check fails, a connection a device opened in the meantime must not outlive
the verdict: the dispatcher refuses it and the gateway closes it.
"""

from __future__ import annotations

import asyncio
import base64
import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
import websockets
from starlette.websockets import WebSocketState

from agentos.gateway import devices as devices_mod
from agentos.gateway import websocket as websocket_mod
from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import AgentBinding
from agentos.gateway.auth import AccessContext
from agentos.gateway.config import AuthConfig, DevicesConfig
from agentos.gateway.devices import DEVICE_SESSION_HEADER, DeviceRegistry, get_device_registry
from agentos.gateway.rpc import RpcContext
from agentos.gateway.rpc.registry import RpcRegistry
from agentos.gateway.websocket import WsConnection, revoke_device
from agentos.gateway.websocket import get_registry as get_connections
from tests.test_gateway.test_devices import (  # noqa: F401
    _REMOTE,
    _TOKEN,
    _call,
    _connect,
    _gateway,
    _Key,
    _signer,
    _Vault,
    paired,
)
from tests.test_gateway.test_rpc_trading import PASSWORD, call, stack  # noqa: F401


def _forge(path: Path) -> _Key:
    """Write a key into the sealed file by hand; the seal no longer matches."""
    intruder = _Key()
    body = json.loads(path.read_text())
    body["devices"].append(
        {
            "device_id": devices_mod.device_id_for(intruder.public),
            "label": "intruder",
            "pubkey": base64.b64encode(intruder.public).decode(),
            "key_format": "p256-raw",
            "created_at": 1,
        }
    )
    path.write_text(json.dumps(body))
    return intruder


def _reboot_locked(registry: DeviceRegistry, path: Path) -> _Vault:
    """Boot the process-wide registry again with the vault locked: it is provisional."""
    vault = _Vault(unlocked=False)
    registry.reset()
    registry.configure(path=path, seal_key=vault)
    registry.load()
    assert registry.state() == "provisional"
    return vault


def _device_ctx(device_id: str, via: str = "device") -> RpcContext:
    access = AccessContext(
        surface=ConnectionSurface.CONTROL,
        admitted=True,
        credential_verified=True,
        operator_via=via,
        device_id=device_id,
    )
    return RpcContext(conn_id="device-conn", access=access)


def _rpc() -> tuple[RpcRegistry, list[str]]:
    """A dispatcher with one method every device connection may call on its proof."""
    registry = RpcRegistry()
    ran: list[str] = []

    async def health(params: Any, ctx: RpcContext) -> dict[str, bool]:
        ran.append(ctx.conn_id)
        return {"ran": True}

    registry.register("health", health)
    return registry, ran


class _Socket:
    """The far end of a connection: the frames it got, and how it was closed.

    A *silent* peer never completes the close handshake.
    """

    def __init__(self, *, silent: bool = False) -> None:
        self.client_state = WebSocketState.CONNECTED
        self.frames: list[dict[str, Any]] = []
        self.closed: tuple[int, str | None] | None = None
        self.silent = silent

    async def send_text(self, text: str) -> None:
        self.frames.append(json.loads(text))

    async def close(self, code: int = 1000, reason: str | None = None) -> None:
        if self.silent:
            await asyncio.Event().wait()
        self.closed = (code, reason)
        self.client_state = WebSocketState.DISCONNECTED

    def events(self) -> list[str]:
        return [frame["event"] for frame in self.frames if frame.get("type") == "event"]


def _ws_conn(conn_id: str, access: AccessContext, *, silent: bool = False) -> WsConnection:
    conn = WsConnection(conn_id=conn_id, ws=_Socket(silent=silent), access=access)  # type: ignore[arg-type]
    conn._start_writer(maxsize=64, enabled=True)
    return conn


def _sock(conn: WsConnection) -> _Socket:
    return conn.ws  # type: ignore[return-value]


async def _settled() -> None:
    """Let the writers and the background closes run (a silent close stays pending)."""
    for _ in range(5):
        await asyncio.sleep(0)
    pending = [t for t in getattr(websocket_mod, "_device_tasks", ()) if not t.done()]
    if pending:
        await asyncio.wait(pending, timeout=0.2)
    for _ in range(5):
        await asyncio.sleep(0)


# ── The dispatcher ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("via", ["device", "device_session"])
async def test_dispatch_refuses_a_device_connection_once_its_registry_is_found_tampered(
    paired: Any,  # noqa: F811
    tmp_path: Path,
    via: str,
) -> None:
    registry, _key, device, _vault = paired
    path = tmp_path / "wallets" / "devices.json"
    intruder = _forge(path)
    vault = _reboot_locked(registry, path)
    rpc, ran = _rpc()
    forged = devices_mod.device_id_for(intruder.public)

    # Provisional: admitted, as before.
    assert (await rpc.dispatch("1", "health", {}, _device_ctx(forged, via))).ok

    vault.unlocked = True
    for device_id in (forged, device.device_id):
        refused = await rpc.dispatch("2", "health", {}, _device_ctx(device_id, via))
        assert not refused.ok and refused.error is not None
        assert refused.error.code == "device.revoked"
    assert ran == ["device-conn"]


async def test_a_provisional_device_whose_seal_checks_out_keeps_working(
    paired: Any,  # noqa: F811
    tmp_path: Path,
) -> None:
    registry, _key, device, _vault = paired
    path = tmp_path / "wallets" / "devices.json"
    vault = _reboot_locked(registry, path)
    rpc, ran = _rpc()

    assert (await rpc.dispatch("1", "health", {}, _device_ctx(device.device_id))).ok
    vault.unlocked = True
    assert (await rpc.dispatch("2", "health", {}, _device_ctx(device.device_id))).ok
    assert registry.state() == "verified"
    assert len(ran) == 2


async def test_a_verified_device_is_unaffected_and_the_check_writes_nothing(
    paired: Any,  # noqa: F811
    tmp_path: Path,
) -> None:
    registry, _key, device, _vault = paired
    path = tmp_path / "wallets" / "devices.json"
    before = (path.read_bytes(), path.stat().st_mtime_ns)
    rpc, ran = _rpc()

    for n in range(20):
        assert (await rpc.dispatch(str(n), "health", {}, _device_ctx(device.device_id))).ok
    assert len(ran) == 20
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before


async def test_dispatch_refuses_a_revoked_device_connection(paired: Any) -> None:  # noqa: F811
    registry, _key, device, _vault = paired
    rpc, ran = _rpc()
    assert registry.revoke(device.device_id) == "revoked"
    refused = await rpc.dispatch("1", "health", {}, _device_ctx(device.device_id))
    assert refused.error is not None and refused.error.code == "device.revoked"
    assert ran == []


# ── The sweep ────────────────────────────────────────────────────────────────


_TAMPERED = "paired devices failed their integrity check"


def _console(conn_id: str = "console", **fields: Any) -> WsConnection:
    """The owner's console on the gateway's machine: no device behind it."""
    access = AccessContext(
        surface=ConnectionSurface.CONTROL, admitted=True, credential_verified=True, **fields
    )
    return _ws_conn(conn_id, access)


def _device_conn(
    conn_id: str, device_id: str, via: str = "device", *, silent: bool = False
) -> WsConnection:
    return _ws_conn(conn_id, _device_ctx(device_id, via).access, silent=silent)


@pytest.fixture
async def connections() -> Any:
    registered: list[WsConnection] = []

    def add(conn: WsConnection) -> WsConnection:
        get_connections().register(conn)
        registered.append(conn)
        return conn

    yield add
    for conn in registered:
        get_connections().unregister(conn.conn_id)
    for task in list(getattr(websocket_mod, "_device_tasks", ())):
        task.cancel()
    for conn in registered:
        await conn._stop_writer()


def _owner_ctx(config: Any) -> RpcContext:
    config.auth = AuthConfig(mode="token", token=_TOKEN, devices=DevicesConfig(mode="required"))
    access = AccessContext(
        surface=ConnectionSurface.CONTROL,
        admitted=True,
        credential_verified=True,
        operator_via="remote",
        private_transport=True,
    )
    return RpcContext("owner", access=access, config=config)


def _locked_service_with_forged_registry(
    registry: DeviceRegistry, parts: dict[str, Any], tmp_path: Path
) -> str:
    """A vault locked at boot, and a registry with a key written in by hand."""
    service = parts["service"]
    service.vault.setup(PASSWORD)
    path = tmp_path / "wallets" / "devices.json"
    intruder = _forge(path)
    service.vault.lock()
    # The registry asks the running gateway's vault, as it does in production.
    registry.reset()
    registry.configure(path=path)
    registry.load()
    assert registry.state() == "provisional"
    return devices_mod.device_id_for(intruder.public)


async def test_a_wallet_unlock_that_finds_the_seal_broken_ends_device_connections(
    paired: Any,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    connections: Any,
    tmp_path: Path,
) -> None:
    """The unlock is where the verdict comes from, so it is where it is acted on."""
    registry, _key, device, _vault = paired
    forged = _locked_service_with_forged_registry(registry, stack, tmp_path)
    session, _ = registry.sessions.mint(forged)

    console = connections(_console())
    by_key = connections(_device_conn("by-key", forged))
    by_passkey = connections(_device_conn("by-passkey", device.device_id, "device_session"))

    res = await call("wallet.unlock", {"password": PASSWORD}, _owner_ctx(stack["config"]))
    assert res.ok, res.error
    assert registry.state() == "tampered"
    assert registry.resolve_session(session) is None
    assert len(registry.sessions) == 0

    # Cut off before the reply: nothing sent from here on reaches them.
    await get_connections().broadcast_control("sessions.changed", {"secret": 1})
    await _settled()
    for conn in (by_key, by_passkey):
        sock = _sock(conn)
        assert sock.closed == (1008, _TAMPERED)
        # The alert is the last thing a device's console hears, so an owner
        # who only reaches the gateway from that device still learns why.
        assert sock.events() == ["trading.integrity.alert"]
    assert _sock(console).closed is None
    heard = _sock(console).events()
    assert heard[0] == "trading.integrity.alert" and heard.count("trading.integrity.alert") == 1
    assert heard[-1] == "sessions.changed"
    # The alert is raised once; the owner can still read the verdict afterwards.
    listed = await call("devices.list", {}, _owner_ctx(stack["config"]))
    assert listed.ok and listed.payload["state"] == "tampered"


async def test_ending_device_connections_waits_on_no_peer(
    paired: Any,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    connections: Any,
    tmp_path: Path,
) -> None:
    """Peers that never finish the close handshake hold up neither the unlock nor a revoke."""
    registry, _key, device, _vault = paired
    forged = _locked_service_with_forged_registry(registry, stack, tmp_path)
    silent = [connections(_device_conn(f"silent-{n}", forged, silent=True)) for n in range(3)]
    console = connections(_console())

    res = await asyncio.wait_for(
        call("wallet.unlock", {"password": PASSWORD}, _owner_ctx(stack["config"])), timeout=1
    )
    assert res.ok, res.error
    await get_connections().broadcast("trading.changed", {"reason": "wallet"})
    await _settled()
    for conn in silent:
        assert _sock(conn).events() == ["trading.integrity.alert"]
        assert _sock(conn).closed is None  # still waiting on its peer, in the background
    heard = _sock(console).events()
    assert heard[0] == "trading.integrity.alert" and heard.count("trading.integrity.alert") == 1


async def test_a_revoke_waits_on_no_peer_and_leaves_other_devices(
    paired: Any,  # noqa: F811
    connections: Any,
) -> None:
    registry, _key, device, _vault = paired
    other = registry.add(label="phone", pubkey=_Key().public)
    lost = connections(_device_conn("lost", device.device_id, silent=True))
    phone = connections(_device_conn("phone", other.device_id))

    assert await asyncio.wait_for(revoke_device(device.device_id), timeout=1) == "revoked"
    await get_connections().broadcast("trading.changed", {})
    await _settled()
    assert _sock(lost).events() == []
    assert _sock(phone).closed is None
    assert _sock(phone).events() == ["trading.changed"]


async def test_a_device_connection_that_only_listens_hears_nothing_once_the_seal_fails(
    paired: Any,  # noqa: F811
    connections: Any,
    tmp_path: Path,
) -> None:
    """The vault may open without any wallet call (auto unlock): the next frame settles it."""
    registry, _key, device, _vault = paired
    path = tmp_path / "wallets" / "devices.json"
    intruder = _forge(path)
    vault = _reboot_locked(registry, path)
    forged = devices_mod.device_id_for(intruder.public)
    console = connections(_console())
    listener = connections(_device_conn("listener", forged))
    subscriber = connections(_device_conn("subscriber", device.device_id))

    await get_connections().broadcast("trading.changed", {"n": 1})
    vault.unlocked = True
    # Something else reads the registry first (an HTTP request's session).
    assert registry.resolve_session("nope") is None
    await get_connections().broadcast_control("sessions.changed", {"n": 2})
    await get_connections().broadcast("trading.changed", {"n": 3})
    await subscriber.send_event("session.event.text_delta", {"n": 4})
    await _settled()

    for conn in (listener, subscriber):
        assert _sock(conn).events() == ["trading.changed", "trading.integrity.alert"]
        assert _sock(conn).closed == (1008, _TAMPERED)
    assert _sock(console).events().count("trading.integrity.alert") == 1
    assert [e for e in _sock(console).events() if e != "trading.integrity.alert"] == [
        "trading.changed",
        "sessions.changed",
        "trading.changed",
    ]


async def test_a_connection_whose_authority_is_not_the_device_stays_and_hears_the_alert(
    paired: Any,  # noqa: F811
    connections: Any,
    tmp_path: Path,
) -> None:
    """The desktop app's own secret is its proof; a device it also named does not end it."""
    registry, _key, device, _vault = paired
    path = tmp_path / "wallets" / "devices.json"
    _forge(path)
    vault = _reboot_locked(registry, path)
    desktop = connections(_console("desktop", operator_via="desktop", device_id=device.device_id))
    rpc, ran = _rpc()

    phone = connections(_device_conn("phone", device.device_id))

    vault.unlocked = True
    # The phone's next call is refused, and that ends what the device held.
    refused = await rpc.dispatch("1", "health", {}, _device_ctx(device.device_id))
    assert refused.error is not None and refused.error.code == "device.revoked"
    await get_connections().broadcast_control("sessions.changed", {})
    await _settled()
    assert _sock(phone).closed is not None
    assert _sock(desktop).closed is None
    assert _sock(desktop).events() == ["trading.integrity.alert", "sessions.changed"]
    # It no longer carries the device, so the dispatcher lets its calls through.
    assert desktop.access.device_id is None
    ctx = RpcContext(conn_id="desktop", access=desktop.access)
    assert (await rpc.dispatch("2", "health", {}, ctx)).ok
    assert ran == ["desktop"]


async def test_an_agent_bound_connection_loses_the_device_and_stays(
    paired: Any,  # noqa: F811
    connections: Any,
    tmp_path: Path,
) -> None:
    """An agent binding outranks a device, so the device it also named does not end it."""
    registry, _key, device, _vault = paired
    path = tmp_path / "wallets" / "devices.json"
    _forge(path)
    vault = _reboot_locked(registry, path)
    agent = connections(
        _console("agent", agent=AgentBinding(via="window"), device_id=device.device_id)
    )
    phone = connections(_device_conn("phone", device.device_id))

    vault.unlocked = True
    websocket_mod.settle_devices()
    await _settled()
    assert _sock(phone).closed == (1008, _TAMPERED)
    assert _sock(agent).closed is None
    assert _sock(agent).events() == ["trading.integrity.alert"]
    assert agent.access.device_id is None and not agent.access.device_signed
    assert agent.access.agent == AgentBinding(via="window")


async def test_a_refused_device_call_ends_the_devices_other_connections(
    paired: Any,  # noqa: F811
    connections: Any,
    tmp_path: Path,
) -> None:
    """When the vault opened some other way, a device call can be the first to notice."""
    registry, _key, device, _vault = paired
    path = tmp_path / "wallets" / "devices.json"
    _forge(path)
    vault = _reboot_locked(registry, path)
    console = connections(_console())
    other = connections(_device_conn("other", device.device_id))
    rpc, _ran = _rpc()

    vault.unlocked = True
    refused = await rpc.dispatch("1", "health", {}, _device_ctx(device.device_id))
    assert refused.error is not None and refused.error.code == "device.revoked"
    await get_connections().broadcast("trading.changed", {})
    await _settled()
    assert _sock(other).events() == ["trading.integrity.alert"]
    assert _sock(other).closed == (1008, _TAMPERED)
    assert _sock(console).closed is None
    assert _sock(console).events() == ["trading.integrity.alert", "trading.changed"]
    # The alert is raised once, whoever asks again.
    await revoke_device(device.device_id)
    await get_connections().broadcast_control("sessions.changed", {})
    await _settled()
    assert _sock(console).events().count("trading.integrity.alert") == 1


async def test_standing_devices_keep_their_connections_and_a_revoke_ends_one(
    paired: Any,  # noqa: F811
    connections: Any,
    tmp_path: Path,
) -> None:
    """A verified device, and a provisional one whose seal checks out, are untouched."""
    registry, _key, device, vault = paired
    path = tmp_path / "wallets" / "devices.json"
    mine = connections(_device_conn("mine", device.device_id))
    before = (path.read_bytes(), path.stat().st_mtime_ns)
    for n in range(5):
        await get_connections().broadcast("trading.changed", {"n": n})
    await _settled()
    assert _sock(mine).events() == ["trading.changed"] * 5
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before

    vault = _reboot_locked(registry, path)
    await get_connections().broadcast("trading.changed", {})
    vault.unlocked = True
    await get_connections().broadcast("trading.changed", {})
    await _settled()
    assert registry.state() == "verified"
    assert _sock(mine).events() == ["trading.changed"] * 7
    assert _sock(mine).closed is None

    assert await revoke_device(device.device_id) == "revoked"
    await _settled()
    assert _sock(mine).closed is not None and _sock(mine).closed[0] == 1008


# ── Against a real server ────────────────────────────────────────────────────


async def test_a_device_socket_opened_while_provisional_ends_when_the_seal_fails(
    paired: Any,  # noqa: F811
    tmp_path: Path,
) -> None:
    registry, key, device, _vault = paired
    path = tmp_path / "wallets" / "devices.json"
    _forge(path)
    vault = _reboot_locked(registry, path)
    async with _gateway() as (host, _app):
        async with (
            websockets.connect(f"ws://{host}/ws", additional_headers=_REMOTE) as ws,
            websockets.connect(f"ws://{host}/ws", additional_headers=_REMOTE) as idle,
            websockets.connect(f"ws://{host}/ws") as console,
        ):
            _challenge, hello = await _connect(ws, sign=_signer(key, device.device_id))
            assert hello["auth"]["operator"]["proved"] is True, hello
            await _connect(idle, sign=_signer(key, device.device_id))
            await _connect(console)
            assert (await _call(ws, "health"))["ok"] is True
            made = await _call(ws, "devices.session.create")
            assert made["ok"] is True, made
            session = made["payload"]["session"]

            vault.unlocked = True
            # The next call is refused by closing the socket, as a revocation
            # does; the alert is the last frame before the close, which says why.
            with pytest.raises(websockets.ConnectionClosed) as closed:
                await _call(ws, "health")
            assert closed.value.rcvd is not None
            assert (closed.value.rcvd.code, closed.value.rcvd.reason) == (1008, _TAMPERED)
            # ...and the device's other socket ends too, not just refused at
            # its next call.
            heard = []
            with pytest.raises(websockets.ConnectionClosed):
                while True:
                    heard.append(json.loads(await asyncio.wait_for(idle.recv(), timeout=5)))
            assert [frame.get("event") for frame in heard][-1:] == ["trading.integrity.alert"]
            alert = json.loads(await asyncio.wait_for(console.recv(), timeout=5))
            assert alert["event"] == "trading.integrity.alert"
            assert alert["payload"]["kind"] == "devices"

            # Its HTTP session is gone with it.
            headers = {"authorization": f"Bearer {_TOKEN}", DEVICE_SESSION_HEADER: session}
            async with httpx.AsyncClient(base_url=f"http://{host}") as http:
                gone = await http.post(
                    "/api/v1/rpc",
                    json={"method": "health", "params": {}},
                    headers={**headers, **_REMOTE},
                )
            assert (gone.status_code, gone.json()["code"]) == (401, "DEVICE_REQUIRED")

            # A new handshake raises no second alert for a console already told.
            async with websockets.connect(f"ws://{host}/ws") as again:
                await _connect(again)
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(console.recv(), timeout=0.3)
    assert get_device_registry().state() == "tampered"


async def test_a_peer_that_never_answers_the_close_holds_up_no_handshake(
    paired: Any,  # noqa: F811
    tmp_path: Path,
) -> None:
    registry, key, device, _vault = paired
    path = tmp_path / "wallets" / "devices.json"
    _forge(path)
    vault = _reboot_locked(registry, path)
    async with _gateway() as (host, _app):
        muted = []
        for _ in range(2):
            sock = await websockets.connect(f"ws://{host}/ws", additional_headers=_REMOTE)
            await _connect(sock, sign=_signer(key, device.device_id))
            sock.transport.pause_reading()
            muted.append(sock)
        try:
            vault.unlocked = True
            started = time.monotonic()
            async with websockets.connect(f"ws://{host}/ws") as console:
                _challenge, hello = await asyncio.wait_for(_connect(console), timeout=10)
                assert hello["type"] == "hello-ok"
                assert time.monotonic() - started < 5
                alert = json.loads(await asyncio.wait_for(console.recv(), timeout=5))
                assert alert["event"] == "trading.integrity.alert"
        finally:
            for sock in muted:
                sock.transport.resume_reading()
                await sock.close()


async def test_a_device_that_stops_standing_during_the_handshake_keeps_no_connection(
    paired: Any,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The verdict can land after the device was verified and before it is registered."""
    registry, key, device, _vault = paired
    path = tmp_path / "wallets" / "devices.json"
    _forge(path)
    vault = _reboot_locked(registry, path)
    verify = registry.verify_connect

    def verify_then_unlock(proof: Any, nonce: str | None) -> Any:
        found = verify(proof, nonce)
        vault.unlocked = True
        return found

    monkeypatch.setattr(registry, "verify_connect", verify_then_unlock)
    async with _gateway() as (host, _app):
        async with websockets.connect(f"ws://{host}/ws", additional_headers=_REMOTE) as ws:
            _challenge, hello = await _connect(ws, sign=_signer(key, device.device_id))
            assert hello["type"] == "hello-ok"
            # No call needed: the connection ends on its own, after the alert.
            heard = []
            with pytest.raises(websockets.ConnectionClosed) as closed:
                while True:
                    heard.append(json.loads(await asyncio.wait_for(ws.recv(), timeout=2)))
            assert [frame.get("event") for frame in heard] == ["trading.integrity.alert"]
            assert closed.value.rcvd is not None and closed.value.rcvd.code == 1008
