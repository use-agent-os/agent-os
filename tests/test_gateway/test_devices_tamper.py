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
from pathlib import Path
from typing import Any

import httpx
import pytest
import websockets

from agentos.gateway import devices as devices_mod
from agentos.gateway.access import ConnectionSurface
from agentos.gateway.auth import AccessContext
from agentos.gateway.config import AuthConfig, DevicesConfig
from agentos.gateway.devices import DEVICE_SESSION_HEADER, DeviceRegistry, get_device_registry
from agentos.gateway.rpc import RpcContext
from agentos.gateway.rpc.registry import RpcRegistry
from agentos.gateway.websocket import get_registry as get_connections
from agentos.gateway.websocket import revoke_device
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


class _Conn:
    """A live connection as the connection registry sees it."""

    def __init__(self, conn_id: str, access: AccessContext) -> None:
        self.conn_id = conn_id
        self.access = access
        self.events: list[str] = []
        self.closed: tuple[int, str] | None = None

    @property
    def authenticated(self) -> bool:
        return self.access.admitted

    async def send_event(self, event: str, payload: Any = None, meta: Any = None) -> None:
        self.events.append(event)

    async def close(self, code: int = 1012, reason: str = "") -> None:
        self.closed = (code, reason)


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


def _console() -> _Conn:
    """The owner's console on the gateway's machine: no device behind it."""
    access = AccessContext(
        surface=ConnectionSurface.CONTROL, admitted=True, credential_verified=True
    )
    return _Conn("console", access)


def _device_conn(conn_id: str, device_id: str, via: str = "device") -> _Conn:
    return _Conn(conn_id, _device_ctx(device_id, via).access)


@pytest.fixture
def connections() -> Any:
    registered: list[_Conn] = []

    def add(conn: _Conn) -> _Conn:
        get_connections().register(conn)  # type: ignore[arg-type]
        registered.append(conn)
        return conn

    yield add
    for conn in registered:
        get_connections().unregister(conn.conn_id)


async def test_a_wallet_unlock_that_finds_the_seal_broken_closes_device_connections(
    paired: Any,  # noqa: F811
    stack: dict[str, Any],  # noqa: F811
    connections: Any,
    tmp_path: Path,
) -> None:
    """The unlock is where the verdict comes from, so it is where it is acted on."""
    registry, _key, device, _vault = paired
    service = stack["service"]
    service.vault.setup(PASSWORD)
    path = tmp_path / "wallets" / "devices.json"
    intruder = _forge(path)
    forged = devices_mod.device_id_for(intruder.public)
    service.vault.lock()
    # The registry asks the running gateway's vault, as it does in production.
    registry.reset()
    registry.configure(path=path)
    registry.load()
    assert registry.state() == "provisional"
    session, _ = registry.sessions.mint(forged)

    console = connections(_console())
    by_key = connections(_device_conn("by-key", forged))
    by_passkey = connections(_device_conn("by-passkey", device.device_id, "device_session"))

    config = stack["config"]
    config.auth = AuthConfig(mode="token", token=_TOKEN, devices=DevicesConfig(mode="required"))
    access = AccessContext(
        surface=ConnectionSurface.CONTROL,
        admitted=True,
        credential_verified=True,
        operator_via="remote",
        private_transport=True,
    )
    res = await call(
        "wallet.unlock", {"password": PASSWORD}, RpcContext("owner", access=access, config=config)
    )
    assert res.ok, res.error

    assert registry.state() == "tampered"
    assert by_key.closed == (1008, "device revoked")
    assert by_passkey.closed == (1008, "device revoked")
    assert console.closed is None
    assert registry.resolve_session(session) is None
    assert len(registry.sessions) == 0
    # The alert is raised once, whoever asks again.
    assert console.events.count("trading.integrity.alert") == 1
    from agentos.gateway.websocket import settle_devices

    await settle_devices()
    assert console.events.count("trading.integrity.alert") == 1


async def test_a_refused_device_call_closes_the_devices_other_connections(
    paired: Any,  # noqa: F811
    connections: Any,
    tmp_path: Path,
) -> None:
    """When the vault opened some other way, the first device call does the sweep."""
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
    assert other.closed == (1008, "device revoked")
    assert console.closed is None
    assert console.events.count("trading.integrity.alert") == 1


async def test_the_sweep_leaves_standing_devices_and_revoke_still_closes_one(
    paired: Any,  # noqa: F811
    connections: Any,
) -> None:
    from agentos.gateway.websocket import settle_devices

    registry, _key, device, _vault = paired
    mine = connections(_device_conn("mine", device.device_id))
    await settle_devices()
    assert mine.closed is None

    assert await revoke_device(device.device_id) == "revoked"
    assert mine.closed == (1008, "device revoked")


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
            # The next call is refused by closing the socket, as a revocation does...
            with pytest.raises(websockets.ConnectionClosed) as closed:
                await _call(ws, "health")
            assert closed.value.rcvd is not None and closed.value.rcvd.code == 1008
            # ...and the device's other socket is closed too, not just refused
            # at its next call.
            with pytest.raises(websockets.ConnectionClosed):
                while True:
                    await asyncio.wait_for(idle.recv(), timeout=5)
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

            # A new handshake raises no second alert.
            async with websockets.connect(f"ws://{host}/ws") as again:
                await _connect(again)
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(console.recv(), timeout=0.3)
    assert get_device_registry().state() == "tampered"
