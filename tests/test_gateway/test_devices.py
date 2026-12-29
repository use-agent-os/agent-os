"""Paired devices: the registry, its seal, sessions, and admission on both transports."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import socket
import tomllib
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
import websockets
from Crypto.Hash import SHA256
from Crypto.PublicKey import ECC
from Crypto.Signature import DSS
from starlette.routing import Route

from agentos.gateway import devices as devices_mod
from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import AgentSurface, get_agent_surface
from agentos.gateway.app import create_gateway_app
from agentos.gateway.auth import AccessContext
from agentos.gateway.config import AuthConfig, DevicesConfig, GatewayConfig
from agentos.gateway.devices import (
    DEVICE_SESSION_HEADER,
    MAX_DEVICES,
    PAIRING_CODE_TTL_S,
    PAIRING_MAX_WRONG,
    SESSION_IDLE_MS,
    SESSION_MAX_MS,
    DevicePairingError,
    DeviceRegistry,
    DeviceRegistryLockedError,
    DeviceRegistryWriteError,
    DeviceSessionStore,
    PairingCodes,
    connect_message,
    get_device_registry,
    get_pairing_codes,
    is_local_request,
)
from agentos.gateway.protocol import MAX_PAYLOAD_BYTES
from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.gateway.rpc.device_classes import (
    DEVICE_METHOD_CLASSES,
    DeviceClassDriftError,
    device_refusal,
    validate_device_classes,
)
from agentos.gateway.rpc.registry import RpcRegistry
from agentos.gateway.ws_transport import GatewayWebSocketProtocol

_TOKEN = "correct-horse-battery-staple-0123456789"
_SEAL = b"s" * 32
#: What a proxy in front of the gateway adds: the request is not this machine's.
_REMOTE = {"x-forwarded-for": "100.101.102.103"}


class _Key:
    """A device's P-256 key, as a desktop app or the CLI would hold it."""

    def __init__(self) -> None:
        self._key = ECC.generate(curve="P-256")
        self.public = self._key.public_key().export_key(format="raw")

    def sign(self, message: bytes) -> str:
        signature = DSS.new(self._key, "fips-186-3", encoding="binary").sign(SHA256.new(message))
        return base64.urlsafe_b64encode(signature).decode("ascii").rstrip("=")

    def proof(self, registry: DeviceRegistry, nonce: str, device_id: str) -> dict[str, str]:
        message = connect_message(registry.gateway_id(), nonce)
        return {"deviceId": device_id, "signature": self.sign(message)}


class _Vault:
    """A vault's seal key: there while unlocked, ``None`` while locked."""

    def __init__(self, unlocked: bool = True) -> None:
        self.unlocked = unlocked

    def __call__(self) -> bytes | None:
        return _SEAL if self.unlocked else None


def _registry(tmp_path: Path, vault: _Vault | None = None, **kwargs: Any) -> DeviceRegistry:
    return DeviceRegistry(
        path=tmp_path / "wallets" / "devices.json", seal_key=vault or _Vault(), **kwargs
    )


# ── The registry ─────────────────────────────────────────────────────────────


def test_a_paired_device_proves_itself_with_its_key(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    key = _Key()
    device = registry.add(label="  My   MacBook ", pubkey=key.public)
    assert device.label == "My MacBook"
    assert len(device.device_id) == 16

    found = registry.verify_connect(key.proof(registry, "nonce-1", device.device_id), "nonce-1")
    assert found is not None and found[0].device_id == device.device_id
    assert found[1] == "verified"
    # The signature answers one nonce, and one gateway.
    assert (
        registry.verify_connect(key.proof(registry, "nonce-1", device.device_id), "nonce-2") is None
    )
    other = _Key()
    assert registry.verify_connect(other.proof(registry, "n", device.device_id), "n") is None
    assert registry.verify_connect({"deviceId": device.device_id, "signature": "!!"}, "n") is None
    assert registry.verify_connect(None, "n") is None
    if os.name != "nt":  # Windows has no owner-only mode bits to read back
        assert (tmp_path / "wallets" / "devices.json").stat().st_mode & 0o777 == 0o600


def test_a_signature_made_by_the_desktop_app_verifies() -> None:
    """A vector from ``node:crypto`` (``dsaEncoding: 'ieee-p1363'``), as
    ``desktop/src/main/device-key.ts`` signs: same message, same encodings."""
    pubkey = base64.urlsafe_b64decode(
        "BIOJ99HvyIIscQeZ_xtH72fpj79ylvcAV5nVnjoAo--6srlT3I2J89Cz_aURXpYPBOf8FNlUXVuw_c-hb_XPt94="
    )
    signature = base64.urlsafe_b64decode(
        "XUYk6mw4AfmoL-MPZFgL-AX6IcOXLL7Ohjo2rFixLnBOYXIcNSBXYlRQcjr9SNLHO57ssIW8caNnE662h_5N0A=="
    )
    message = connect_message("gw-interop", "nonce-interop")
    assert devices_mod.verify_p256(pubkey, message, signature)
    assert not devices_mod.verify_p256(
        pubkey, connect_message("gw-other", "nonce-interop"), signature
    )


def test_a_signature_for_another_gateway_is_refused(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    key = _Key()
    device = registry.add(label="laptop", pubkey=key.public)
    elsewhere = {"deviceId": device.device_id, "signature": key.sign(connect_message("other", "n"))}
    assert registry.verify_connect(elsewhere, "n") is None


def test_a_device_written_into_the_file_while_running_is_not_a_device(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    registry.add(label="laptop", pubkey=_Key().public)
    # Another gateway instance, sharing the vault key, pairs a second device
    # into the same file: the running one read the file at boot and never again.
    intruder = _Key()
    second = _registry(tmp_path)
    added = second.add(label="intruder", pubkey=intruder.public)
    assert registry.get(added.device_id) is None
    assert registry.verify_connect(intruder.proof(registry, "n", added.device_id), "n") is None


def test_adding_needs_the_vault_unlocked(tmp_path: Path) -> None:
    registry = _registry(tmp_path, _Vault(unlocked=False))
    with pytest.raises(DeviceRegistryLockedError):
        registry.add(label="laptop", pubkey=_Key().public)


def test_a_registry_loaded_while_locked_is_provisional_until_the_unlock(tmp_path: Path) -> None:
    key = _Key()
    device = _registry(tmp_path).add(label="laptop", pubkey=key.public)

    vault = _Vault(unlocked=False)
    booted = _registry(tmp_path, vault)
    assert booted.state() == "provisional"
    found = booted.verify_connect(key.proof(booted, "n", device.device_id), "n")
    assert found is not None and found[1] == "provisional"

    vault.unlocked = True
    assert booted.state() == "verified"
    found = booted.verify_connect(key.proof(booted, "m", device.device_id), "m")
    assert found is not None and found[1] == "verified"


def test_a_device_added_to_the_file_by_hand_fails_the_seal(tmp_path: Path) -> None:
    key = _Key()
    device = _registry(tmp_path).add(label="laptop", pubkey=key.public)
    path = tmp_path / "wallets" / "devices.json"
    body = json.loads(path.read_text())
    intruder = _Key()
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

    vault = _Vault(unlocked=False)
    booted = _registry(tmp_path, vault)
    assert booted.state() == "provisional"
    assert booted.take_alert() is None
    vault.unlocked = True
    assert booted.state() == "tampered"
    # Nobody is admitted, the honest device included, and the alert fires once.
    assert booted.verify_connect(key.proof(booted, "n", device.device_id), "n") is None
    assert booted.standing(device.device_id) is None
    alert = booted.take_alert()
    assert alert is not None and alert["kind"] == "devices"
    assert booted.take_alert() is None
    with pytest.raises(DeviceRegistryLockedError):
        booted.add(label="again", pubkey=_Key().public)


@pytest.mark.parametrize(
    "damage", ["not json", '{"version": 9}', '{"version": 1, "devices": [{}]}']
)
def test_an_unreadable_file_admits_nobody(tmp_path: Path, damage: str) -> None:
    path = tmp_path / "wallets" / "devices.json"
    path.parent.mkdir(parents=True)
    path.write_text(damage)
    registry = _registry(tmp_path)
    assert registry.state() == "tampered"
    assert registry.list() == []


def test_revoking_works_while_the_vault_is_locked_and_survives_a_restart(tmp_path: Path) -> None:
    key = _Key()
    device = _registry(tmp_path).add(label="laptop", pubkey=key.public)

    vault = _Vault(unlocked=False)
    booted = _registry(tmp_path, vault)
    session, _expires = booted.sessions.mint(device.device_id)
    assert booted.resolve_session(session) is not None
    epoch = booted.epoch

    assert booted.revoke(device.device_id) == "revoked"
    assert booted.epoch == epoch + 1
    assert booted.resolve_session(session) is None
    assert booted.verify_connect(key.proof(booted, "n", device.device_id), "n") is None
    assert booted.revoke(device.device_id) is None
    assert booted.revoke("nobody") is None

    # Still locked after a restart: the revocation list is read back.
    again = _registry(tmp_path, vault)
    assert again.get(device.device_id) is None
    assert again.epoch == epoch + 1
    # The first unlock checks the seal and takes the device out of the sealed set.
    vault.unlocked = True
    assert again.state() == "verified"
    assert json.loads((tmp_path / "wallets" / "devices.json").read_text())["devices"] == []
    with pytest.raises(ValueError, match="revoked"):
        again.add(label="laptop", pubkey=key.public)


def test_sessions_end_when_idle_and_at_their_longest_life() -> None:
    now = [1_000_000]
    store = DeviceSessionStore(clock_ms=lambda: now[0])
    session, expires_at = store.mint("dev")
    assert expires_at == now[0] + SESSION_MAX_MS
    now[0] += SESSION_IDLE_MS - 1
    assert store.resolve(session) == "dev"  # used: the idle limit slides
    now[0] += SESSION_IDLE_MS - 1
    assert store.resolve(session) == "dev"
    now[0] += SESSION_IDLE_MS
    assert store.resolve(session) is None

    kept, _ = store.mint("dev")
    for _ in range(SESSION_MAX_MS // (SESSION_IDLE_MS - 1) + 1):
        now[0] += SESSION_IDLE_MS - 1
        store.resolve(kept)
    assert store.resolve(kept) is None  # used all along, still over
    assert store.resolve("") is None and store.resolve(None) is None

    a, _ = store.mint("a")
    b, _ = store.mint("b")
    assert store.revoke_device("a") == 1
    assert store.resolve(a) is None and store.resolve(b) == "b"


@pytest.mark.parametrize(
    ("peer", "headers", "local"),
    [
        ("127.0.0.1", {}, True),
        ("::1", {}, True),
        ("127.0.0.1", {"x-forwarded-for": "100.64.0.9"}, False),  # Tailscale Serve
        ("127.0.0.1", {"forwarded": "for=1.2.3.4"}, False),
        ("127.0.0.1", {"x-real-ip": "1.2.3.4"}, False),
        ("100.64.0.9", {}, False),  # tailnet bind
        ("192.168.1.20", {}, False),
        (None, {}, False),
        ("testclient", {}, False),
    ],
)
def test_local_means_loopback_with_no_proxy_in_between(
    peer: str | None, headers: dict[str, str], local: bool
) -> None:
    assert is_local_request(peer, headers) is local


# ── Ranking (gateway.agent_surface) ──────────────────────────────────────────


def test_bind_ranks_a_verified_device_with_the_desktop_secret() -> None:
    surface = AgentSurface()
    with surface.exec_window("agent:main:s1"):
        assert surface.bind({}, device="verified", devices_required=True) is None
        # Unchecked seal: like the operator file, below an agent's exec window.
        window = surface.bind({}, device="provisional", devices_required=True)
        assert window is not None and window.via == "window"
    assert surface.bind({}, device="provisional", devices_required=True) is None


def test_bind_keeps_an_agent_an_agent_whatever_device_it_proves() -> None:
    surface = AgentSurface()
    token = surface.mint_token("agent:main:s1", "main")
    for auth in ({"agentToken": token}, {"agentToken": "made-up"}):
        binding = surface.bind(auth, device="verified", devices_required=True)
        assert binding is not None and binding.via == "token"
    process = surface.bind({}, agent_process=True, device="verified", devices_required=True)
    assert process is not None and process.via == "process"


def test_bind_no_longer_takes_the_remote_token_once_devices_are_required() -> None:
    surface = AgentSurface()
    assert surface.bind({}, remote_operator=True) is None
    unbound = surface.bind({}, remote_operator=True, devices_required=True)
    assert unbound is not None and unbound.via == "unbound"
    assert surface.bind({}, remote_operator=True, device="verified", devices_required=True) is None


def test_attach_names_the_device_and_how_it_proved(tmp_path: Path) -> None:
    registry = _registry(tmp_path)
    key = _Key()
    device = registry.add(label="laptop", pubkey=key.public)
    found = registry.verify_connect(key.proof(registry, "n", device.device_id), "n")
    access = AccessContext(
        surface=ConnectionSurface.CONTROL, admitted=True, credential_verified=True
    )
    surface = AgentSurface()

    proved = surface.attach(access, {}, device=found, device_signed=True, devices_required=True)
    assert (proved.agent, proved.operator_via) == (None, "device")
    assert (proved.device_id, proved.device_signed) == (device.device_id, True)

    # An agent token outranks it; the device is still named on the context.
    agent = surface.attach(
        access, {"agentToken": "x"}, device=found, device_signed=True, devices_required=True
    )
    assert agent.agent is not None and agent.operator_via is None
    assert agent.device_id == device.device_id


# ── The method table ─────────────────────────────────────────────────────────


def test_every_registered_method_is_classified_for_device_connections() -> None:
    methods = get_dispatcher().methods()
    validate_device_classes(methods)
    table = DEVICE_METHOD_CLASSES["device"]
    assert set(table) == set(methods)
    # What releases money or a key, pairs another device, publishes an agent's
    # change, or changes what reaches the owner's system context needs a signed request.
    assert {m for m, c in table.items() if c == "signed"} == {
        "devices.pair.mint",
        "learning.preferences.update",
        "trading.bracket.approve",
        "trading.bracket.resume",
        "trading.dca.approve",
        "trading.dca.resume",
        "trading.dca.update",
        "trading.orders.approve",
        "trading.trigger.approve",
        "trading.trigger.resume",
        "wallet.export",
        "wallet.exportBatch",
        "work.change.approve",
    }
    # The safe direction never does.
    for method in (
        "devices.revoke",
        "devices.session.revoke",
        "trading.orders.reject",
        "trading.dca.pause",
        "trading.dca.stop",
        "trading.trigger.reject",
        "trading.bracket.stop",
        "wallet.lock",
        "work.change.discard",
    ):
        assert table[method] == "session", method
    assert {m for m, c in table.items() if c == "refused"} == {
        "devices.enroll.complete",
        "devices.pair.approve",
        "devices.pair.list",
        "devices.pair.reject",
        "devices.pair.request",
        "devices.token.revoke",
        "devices.token.rotate",
        "node.pair.approve",
        "plugins.call",
    }


def test_a_method_missing_from_the_table_or_gone_from_the_registry_is_drift() -> None:
    methods = get_dispatcher().methods()
    with pytest.raises(DeviceClassDriftError, match="not classified.*brand.new"):
        validate_device_classes([*methods, "brand.new"])
    with pytest.raises(DeviceClassDriftError, match="not registered"):
        validate_device_classes(methods[1:])


def test_only_device_connections_are_held_to_the_table() -> None:
    assert device_refusal("brand.new", None) is None
    assert device_refusal("brand.new", "desktop") is None
    assert device_refusal("brand.new", "remote") is None
    assert device_refusal("health", "device") is None
    assert "not classified" in (device_refusal("brand.new", "device") or "")
    # A browser session has its own table, and the same rule for what is in none.
    assert device_refusal("health", "device_session") is None
    assert device_refusal("wallet.unlock", "device_session") is None  # asked to sign instead
    assert "not classified" in (device_refusal("brand.new", "device_session") or "")


async def test_dispatch_refuses_an_unclassified_method_to_a_device_connection() -> None:
    registry = RpcRegistry()

    async def handler(params: Any, ctx: RpcContext) -> dict[str, bool]:
        return {"ran": True}

    registry.register("brand.new", handler)

    def ctx(via: str | None) -> RpcContext:
        access = AccessContext(
            surface=ConnectionSurface.CONTROL,
            admitted=True,
            credential_verified=True,
            operator_via=via,
            device_id="d" * 16 if via == "device" else None,
        )
        return RpcContext(conn_id="t", access=access)

    refused = await registry.dispatch("1", "brand.new", {}, ctx("device"))
    assert not refused.ok and refused.error is not None
    assert refused.error.code == "UNAUTHORIZED"
    assert refused.error.details == {"code": "DEVICE_METHOD_REFUSED"}
    assert (await registry.dispatch("2", "brand.new", {}, ctx("remote"))).ok


# ── Admission, against a real server ─────────────────────────────────────────


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture
def paired(tmp_path: Path) -> Any:
    """The process-wide registry with one paired device, and the surface reset."""
    registry = get_device_registry()
    registry.reset()
    vault = _Vault()
    registry.configure(path=tmp_path / "wallets" / "devices.json", seal_key=vault)
    key = _Key()
    device = registry.add(label="laptop", pubkey=key.public)
    get_agent_surface().reset()
    get_pairing_codes().reset()
    yield registry, key, device, vault
    registry.reset()
    get_pairing_codes().reset()
    get_agent_surface().reset()


@contextlib.asynccontextmanager
async def _gateway(
    mode: str = "required", *, config_path: Path | None = None
) -> AsyncIterator[tuple[str, Any]]:
    port = _free_port()
    gateway = GatewayConfig(
        auth=AuthConfig(mode="token", token=_TOKEN, devices=DevicesConfig(mode=mode)),
        # A test that lets a config write through names where it lands.
        **({"config_path": str(config_path)} if config_path is not None else {}),
    )
    app = create_gateway_app(gateway)
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            lifespan="off",
            ws=GatewayWebSocketProtocol,
            ws_max_size=MAX_PAYLOAD_BYTES,
            proxy_headers=False,
        )
    )
    setattr(server, "capture_signals", contextlib.nullcontext)
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    try:
        yield f"127.0.0.1:{port}", app
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, timeout=10)


async def _connect(
    ws: Any, auth: dict[str, Any] | None = None, *, sign: Any = None
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Answer the challenge; returns ``(challenge payload, hello or error frame)``."""
    challenge = json.loads(await ws.recv())["payload"]
    params: dict[str, Any] = {"minProtocol": 3, "maxProtocol": 3, "auth": {"token": _TOKEN}}
    params["auth"].update(auth or {})
    if sign is not None:
        params["auth"]["device"] = sign(challenge)
    await ws.send(json.dumps({"type": "req", "id": "c", "method": "connect", "params": params}))
    return challenge, json.loads(await ws.recv())


async def _call(ws: Any, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    await ws.send(json.dumps({"type": "req", "id": "r", "method": method, "params": params or {}}))
    while True:
        frame = json.loads(await asyncio.wait_for(ws.recv(), timeout=5))
        if frame.get("type") == "res" and frame.get("id") == "r":
            return dict(frame)


def _signer(key: _Key, device_id: str) -> Any:
    def sign(challenge: dict[str, Any]) -> dict[str, str]:
        message = connect_message(challenge["gatewayId"], challenge["nonce"])
        return {"deviceId": device_id, "signature": key.sign(message)}

    return sign


async def test_off_changes_nothing_on_the_wire(paired: Any) -> None:
    async with _gateway(mode="off") as (host, _app):
        async with websockets.connect(f"ws://{host}/ws", additional_headers=_REMOTE) as ws:
            challenge, hello = await _connect(ws)
            assert set(challenge) == {"nonce", "ts"}
            assert hello["type"] == "hello-ok"
            assert "devices" not in hello["auth"]


async def test_the_token_alone_from_another_machine_only_allows_pairing(
    paired: Any,
) -> None:
    from agentos.gateway.websocket import get_registry

    _registry_, key, device, _vault = paired
    # A wrong signature, or a device nobody paired, is the token alone too.
    for sign in (None, _signer(_Key(), device.device_id), _signer(key, "0" * 16)):
        async with _gateway() as (host, _app):
            async with websockets.connect(f"ws://{host}/ws", additional_headers=_REMOTE) as ws:
                challenge, hello = await _connect(ws, sign=sign)
                assert challenge["gatewayId"]
                assert hello["type"] == "hello-ok", hello
                assert hello["auth"]["devices"] == {"mode": "required", "epoch": 0, "enroll": True}
                assert hello["auth"]["operator"]["proved"] is False
                for method in ("health", "config.get", "devices.list", "devices.pair.mint"):
                    refused = await _call(ws, method)
                    assert refused["error"]["code"] == "UNAUTHORIZED", method
                    assert "enroll surface" in refused["error"]["message"]
                # It is sent no events, not even the ones every connection gets.
                await get_registry().broadcast("trading.changed", {"x": 1})
                await get_registry().broadcast_control("approval.requested", {"x": 1})
                with pytest.raises(TimeoutError):
                    await asyncio.wait_for(ws.recv(), timeout=0.3)


async def test_a_wrong_gateway_token_is_not_admitted_to_pairing(paired: Any) -> None:
    async with _gateway() as (host, _app):
        async with websockets.connect(f"ws://{host}/ws", additional_headers=_REMOTE) as ws:
            json.loads(await ws.recv())
            params = {"minProtocol": 3, "maxProtocol": 3, "auth": {"token": "wrong"}}
            await ws.send(
                json.dumps({"type": "req", "id": "c", "method": "connect", "params": params})
            )
            refused = json.loads(await ws.recv())
            assert refused["ok"] is False and refused["error"]["code"] == "UNAUTHORIZED"


async def test_a_local_connection_needs_no_device(paired: Any) -> None:
    async with _gateway() as (host, _app):
        async with websockets.connect(f"ws://{host}/ws") as ws:
            _challenge, hello = await _connect(ws)
            assert hello["type"] == "hello-ok"
            assert hello["auth"]["devices"] == {"mode": "required", "epoch": 0, "enroll": False}
            # As before devices: no secret, so not the operator.
            assert hello["auth"]["operator"]["proved"] is False


async def test_a_paired_device_is_the_operator_behind_a_proxy_and_on_a_direct_bind(
    paired: Any,
) -> None:
    _registry_, key, device, _vault = paired
    async with _gateway() as (host, _app):
        # Tailscale Serve (loopback peer, forwarding header) and a client with
        # no proxy in front get the same answer from the same proof.
        for headers in (_REMOTE, {}):
            async with websockets.connect(f"ws://{host}/ws", additional_headers=headers) as ws:
                _challenge, hello = await _connect(ws, sign=_signer(key, device.device_id))
                assert hello["type"] == "hello-ok", hello
                assert hello["auth"]["operator"]["proved"] is True


async def test_an_agent_token_beside_a_device_proof_is_still_an_agent(paired: Any) -> None:
    _registry_, key, device, _vault = paired
    async with _gateway() as (host, _app):
        async with websockets.connect(f"ws://{host}/ws", additional_headers=_REMOTE) as ws:
            _challenge, hello = await _connect(
                ws, {"agentToken": "made-up"}, sign=_signer(key, device.device_id)
            )
            assert hello["auth"]["operator"] == {
                "proved": False,
                "via": "token",
                "presented": False,
            }


async def test_a_device_in_an_exec_window_is_an_agent_until_the_vault_unlocks(
    paired: Any, tmp_path: Path
) -> None:
    registry, key, device, _vault = paired
    # Boot again with the vault locked: the seal is unchecked.
    vault = _Vault(unlocked=False)
    registry.reset()
    registry.configure(path=tmp_path / "wallets" / "devices.json", seal_key=vault)
    async with _gateway() as (host, _app):
        with get_agent_surface().exec_window("agent:main:s1"):
            async with websockets.connect(f"ws://{host}/ws", additional_headers=_REMOTE) as ws:
                _challenge, hello = await _connect(ws, sign=_signer(key, device.device_id))
                assert hello["auth"]["operator"]["via"] == "window"
            vault.unlocked = True
            async with websockets.connect(f"ws://{host}/ws", additional_headers=_REMOTE) as ws:
                _challenge, hello = await _connect(ws, sign=_signer(key, device.device_id))
                assert hello["auth"]["operator"]["proved"] is True


async def test_rotation_only_invalidates_sessions_of_the_signing_device(paired: Any) -> None:
    from agentos.gateway.rpc_devices import _devices_session_create

    registry, _, device, _ = paired
    ctx = RpcContext(
        conn_id="device",
        access=AccessContext(
            surface=ConnectionSurface.CONTROL,
            admitted=True,
            credential_verified=True,
            operator_via="device",
            device_id=device.device_id,
            device_signed=True,
        ),
    )
    other, _ = registry.sessions.mint("another-device")
    first = await _devices_session_create({}, ctx)
    second = await _devices_session_create({"rotate": False}, ctx)
    with pytest.raises(ValueError, match="boolean"):
        await _devices_session_create({"rotate": "false"}, ctx)
    assert registry.sessions.resolve(first["session"]) == device.device_id
    assert registry.sessions.resolve(second["session"]) == device.device_id
    fresh = await _devices_session_create({"rotate": True, "deviceId": "another-device"}, ctx)
    assert registry.sessions.resolve(first["session"]) is None
    assert registry.sessions.resolve(second["session"]) is None
    assert registry.sessions.resolve(other) == "another-device"
    assert registry.sessions.resolve(fresh["session"]) == device.device_id


def _session_ctx(device_id: str | None = None, **access: Any) -> RpcContext:
    """A Control connection as the handlers of ``rpc_devices`` see it."""
    return RpcContext(
        conn_id="c",
        access=AccessContext(
            surface=ConnectionSurface.CONTROL,
            admitted=True,
            credential_verified=True,
            device_id=device_id,
            **access,
        ),
    )


def test_ending_a_devices_sessions_leaves_it_paired_and_the_others_alone(paired: Any) -> None:
    registry, _, device, vault = paired
    other = registry.add(label="phone", pubkey=_Key().public)
    mine = [registry.sessions.mint(device.device_id)[0] for _ in range(2)]
    theirs, _ = registry.sessions.mint(other.device_id)

    assert registry.end_sessions(device.device_id) == 2
    assert [registry.sessions.resolve(value) for value in mine] == [None, None]
    assert registry.sessions.resolve(theirs) == other.device_id
    assert registry.epoch == 0  # nobody was unpaired
    assert registry.standing(device.device_id) == "verified"
    # Nothing left to end is not an error; a device that is not paired is.
    assert registry.end_sessions(device.device_id) == 0
    assert registry.end_sessions("nobody") is None
    assert registry.end_sessions(None) is None
    # Taking access away never waits for the vault.
    vault.unlocked = False
    assert registry.end_sessions(other.device_id) == 1
    assert registry.revoke(other.device_id) == "revoked"
    assert registry.end_sessions(other.device_id) is None


async def test_a_device_ends_its_own_sessions_and_nobody_elses(paired: Any) -> None:
    from agentos.gateway.rpc.registry import RpcHandlerError
    from agentos.gateway.rpc_devices import _devices_session_create, _devices_session_revoke

    registry, _, device, _ = paired
    other = registry.add(label="phone", pubkey=_Key().public)
    ctx = _session_ctx(device.device_id, operator_via="device", device_signed=True)
    theirs, _ = registry.sessions.mint(other.device_id)
    first = await _devices_session_create({}, ctx)
    second = await _devices_session_create({}, ctx)

    # Another device's id is refused outright, not quietly turned into its own.
    for target in (other.device_id, "nobody"):
        with pytest.raises(RpcHandlerError) as refused:
            await _devices_session_revoke({"deviceId": target}, ctx)
        assert refused.value.code == "devices.operator_required", target
    for bad in ("", 7, ["x"]):
        with pytest.raises(ValueError, match="deviceId"):
            await _devices_session_revoke({"deviceId": bad}, ctx)
    assert registry.sessions.resolve(theirs) == other.device_id
    assert registry.sessions.resolve(first["session"]) == device.device_id

    ended = await _devices_session_revoke({}, ctx)
    assert ended == {"deviceId": device.device_id, "ended": 2}
    assert registry.sessions.resolve(first["session"]) is None
    assert registry.sessions.resolve(second["session"]) is None
    assert registry.sessions.resolve(theirs) == other.device_id
    # Naming itself is the same call, and nothing left to end is not an error.
    again = await _devices_session_revoke({"deviceId": device.device_id}, ctx)
    assert again == {"deviceId": device.device_id, "ended": 0}
    # Still paired: it takes a new session with the proof it always needed.
    fresh = await _devices_session_create({}, ctx)
    assert registry.sessions.resolve(fresh["session"]) == device.device_id
    assert [d["deviceId"] for d in registry.list()].count(device.device_id) == 1


async def test_ending_sessions_asks_the_proof_a_session_is_made_with(paired: Any) -> None:
    from agentos.gateway.agent_surface import AgentBinding
    from agentos.gateway.rpc.registry import RpcHandlerError
    from agentos.gateway.rpc_devices import _devices_session_revoke

    registry, _, device, _ = paired
    session, _ = registry.sessions.mint(device.device_id)
    target = {"deviceId": device.device_id}
    agent = AgentBinding(via="token")
    refusals = {
        # A connection that rides on a session (a browser), with or without an id.
        "devices.proof_required": [
            _session_ctx(device.device_id, operator_via="device_session", device_session="d"),
            # A device named on a connection its key did not sign.
            _session_ctx(device.device_id, operator_via="device", device_signed=False),
            _session_ctx(None, operator_via="device", device_signed=True),
        ],
        "devices.operator_required": [
            # The gateway token alone, from here or from another machine.
            _session_ctx(None, operator_via=None, local=True),
            _session_ctx(None, operator_via="remote", local=False),
            # The operator file or a console proof, carried to another machine.
            _session_ctx(None, operator_via="file", local=False),
            _session_ctx(None, operator_via="proof", local=None),
            # An agent, whatever else its connection proved.
            _session_ctx(None, operator_via="desktop", agent=agent),
            _session_ctx(device.device_id, operator_via="device", device_signed=True, agent=agent),
            _session_ctx(device.device_id, device_signed=True, agent=agent),
        ],
    }
    for code, contexts in refusals.items():
        for ctx in contexts:
            for params in (target, {}, None):
                with pytest.raises(RpcHandlerError) as refused:
                    await _devices_session_revoke(params, ctx)
                assert refused.value.code == code, (ctx.access, params)
    not_admitted = RpcContext(
        conn_id="c",
        access=AccessContext(
            surface=ConnectionSurface.CONTROL,
            admitted=False,
            credential_verified=False,
            operator_via="desktop",
        ),
    )
    with pytest.raises(RpcHandlerError) as refused:
        await _devices_session_revoke(target, not_admitted)
    assert refused.value.code == "devices.operator_required"
    assert registry.sessions.resolve(session) == device.device_id


async def test_the_owner_ends_the_sessions_of_any_paired_device(paired: Any) -> None:
    from agentos.gateway.rpc.registry import RpcHandlerError
    from agentos.gateway.rpc_devices import _devices_session_revoke

    registry, _, device, _ = paired
    other = registry.add(label="phone", pubkey=_Key().public)
    theirs, _ = registry.sessions.mint(other.device_id)
    for ctx in (
        _session_ctx(None, operator_via="desktop"),
        _session_ctx(None, operator_via="file", local=True),
        _session_ctx(None, operator_via="proof", local=True),
    ):
        registry.sessions.mint(device.device_id)
        ended = await _devices_session_revoke({"deviceId": device.device_id}, ctx)
        assert ended == {"deviceId": device.device_id, "ended": 1}
    owner = _session_ctx(None, operator_via="desktop")
    assert (await _devices_session_revoke({"deviceId": device.device_id}, owner))["ended"] == 0
    assert registry.sessions.resolve(theirs) == other.device_id
    # The owner names the device: there is no "mine" to fall back on.
    for params in (None, {}, {"deviceId": ""}, {"deviceId": 3}):
        with pytest.raises(ValueError, match="deviceId"):
            await _devices_session_revoke(params, owner)
    with pytest.raises(RpcHandlerError) as unknown:
        await _devices_session_revoke({"deviceId": "nobody"}, owner)
    assert unknown.value.code == "devices.unknown"
    assert registry.revoke(other.device_id) == "revoked"
    with pytest.raises(RpcHandlerError) as unpaired:
        await _devices_session_revoke({"deviceId": other.device_id}, owner)
    assert unpaired.value.code == "devices.unknown"


async def test_sessions_ended_by_the_owner_stop_working_and_the_device_stays(host: Any) -> None:
    registry, key, device, _vault = host
    async with _gateway() as (addr, _app):
        async with (
            websockets.connect(f"ws://{addr}/ws", additional_headers=_REMOTE) as ws,
            websockets.connect(f"ws://{addr}/ws") as app,
            httpx.AsyncClient(base_url=f"http://{addr}") as http,
        ):
            await _connect(ws, sign=_signer(key, device.device_id))
            await _connect(app, {"operatorSecret": "spawn-secret"})
            session = (await _call(ws, "devices.session.create"))["payload"]["session"]
            headers = {"authorization": f"Bearer {_TOKEN}", **_REMOTE}
            body = {"method": "health", "params": {}}

            async def status(value: str) -> int:
                sent = {**headers, DEVICE_SESSION_HEADER: value}
                return (await http.post("/api/v1/rpc", json=body, headers=sent)).status_code

            assert await status(session) == 200
            # The gateway token from another machine is not the owner.
            async with websockets.connect(f"ws://{addr}/ws", additional_headers=_REMOTE) as far:
                await _connect(far, {"operatorSecret": "file-secret"})
                refused = await _call(far, "devices.session.revoke", {"deviceId": device.device_id})
                assert refused["ok"] is False, refused
            assert await status(session) == 200

            ended = await _call(app, "devices.session.revoke", {"deviceId": device.device_id})
            assert ended["ok"] is True, ended
            assert ended["payload"] == {"deviceId": device.device_id, "ended": 1}
            assert await status(session) == 401

            # The device is still paired, its signed socket still open.
            listed = (await _call(app, "devices.list"))["payload"]
            assert [d["deviceId"] for d in listed["devices"]] == [device.device_id]
            assert listed["epoch"] == 0
            assert (await _call(ws, "health"))["ok"] is True
            fresh = (await _call(ws, "devices.session.create"))["payload"]["session"]
            assert await status(fresh) == 200
            # And it may end its own, over the wire, without naming itself.
            own = await _call(ws, "devices.session.revoke")
            assert own["payload"] == {"deviceId": device.device_id, "ended": 1}, own
            assert await status(fresh) == 401
            assert (await _call(ws, "health"))["ok"] is True


async def test_a_session_carries_the_device_over_http_and_ends_with_it(paired: Any) -> None:
    from agentos.gateway.websocket import revoke_device

    registry, key, device, vault = paired
    async with _gateway() as (host, _app):
        async with websockets.connect(f"ws://{host}/ws", additional_headers=_REMOTE) as ws:
            await _connect(ws, sign=_signer(key, device.device_id))
            made = await _call(ws, "devices.session.create")
            assert made["ok"] is True, made
            session = made["payload"]["session"]
            assert made["payload"]["header"] == DEVICE_SESSION_HEADER

            headers = {"authorization": f"Bearer {_TOKEN}", **_REMOTE}
            async with httpx.AsyncClient(base_url=f"http://{host}") as http:
                body = {"method": "health", "params": {}}
                bare = await http.post("/api/v1/rpc", json=body, headers=headers)
                assert (bare.status_code, bare.json()["code"]) == (401, "DEVICE_REQUIRED")
                wrong = await http.post(
                    "/api/v1/rpc", json=body, headers={**headers, DEVICE_SESSION_HEADER: "nope"}
                )
                assert wrong.status_code == 401
                ok = await http.post(
                    "/api/v1/rpc", json=body, headers={**headers, DEVICE_SESSION_HEADER: session}
                )
                assert ok.status_code == 200, ok.text
                # The session without the gateway token is nothing.
                tokenless = await http.post(
                    "/api/v1/rpc", json=body, headers={**_REMOTE, DEVICE_SESSION_HEADER: session}
                )
                assert tokenless.status_code == 401

                # A session is for HTTP only: a socket has to answer the
                # challenge with the key, so a copied session opens none.
                async with websockets.connect(
                    f"ws://{host}/ws",
                    additional_headers={**_REMOTE, DEVICE_SESSION_HEADER: session},
                ) as rider:
                    _challenge, hello = await _connect(rider)
                    # The token still lets it redeem a pairing code; the
                    # session made it nobody.
                    assert hello["auth"]["devices"]["enroll"] is True
                    assert hello["auth"]["operator"]["proved"] is False
                    assert (await _call(rider, "devices.list"))["ok"] is False

                # Revoked while the vault is locked: the socket closes, the session ends.
                vault.unlocked = False
                assert await revoke_device(device.device_id) == "revoked"
                with pytest.raises(websockets.ConnectionClosed):
                    await asyncio.wait_for(ws.recv(), timeout=5)
                gone = await http.post(
                    "/api/v1/rpc", json=body, headers={**headers, DEVICE_SESSION_HEADER: session}
                )
                assert (gone.status_code, gone.json()["code"]) == (401, "DEVICE_REQUIRED")
        assert registry.epoch == 1


@pytest.mark.skipif(os.name == "nt", reason="directory modes are POSIX")
def test_a_revocation_that_cannot_be_saved_says_so(tmp_path: Path) -> None:
    """The device is out now, and back after a restart: the caller has to be told."""
    vault = _Vault()
    path = tmp_path / "wallets" / "devices.json"
    registry = DeviceRegistry(path=path, seal_key=vault)
    device = registry.add(label="lost phone", pubkey=_Key().public)
    kept = registry.add(label="laptop", pubkey=_Key().public)
    path.parent.chmod(0o500)
    try:
        assert registry.revoke(device.device_id) == "not_persisted"
        assert registry.standing(device.device_id) is None  # out, in this process
        # Pairing is all or nothing: a device that would vanish at restart is not paired.
        with pytest.raises(DeviceRegistryWriteError):
            registry.add(label="tablet", pubkey=_Key().public)
        assert [d["deviceId"] for d in registry.list()] == [kept.device_id]
    finally:
        path.parent.chmod(0o700)
    reloaded = DeviceRegistry(path=path, seal_key=vault)
    assert reloaded.state() == "verified"
    assert reloaded.standing(device.device_id) is not None  # which is why it must be said
    assert registry.revoke(kept.device_id) == "revoked"


async def test_a_connection_that_proved_no_operator_cannot_stop_requiring_devices(
    paired: Any,
) -> None:
    """Loopback with the token only (what a TCP forwarder's clients look like)."""
    async with _gateway() as (host, app):
        async with websockets.connect(f"ws://{host}/ws") as ws:
            _challenge, hello = await _connect(ws)
            assert hello["auth"]["operator"]["proved"] is False
            for method, params in (
                ("config.set", {"path": "auth.devices.mode", "value": "off"}),
                ("config.patch", {"patch": {"auth": {"devices": {"mode": "off"}}}}),
                ("config.apply", {"config": {"auth": {"devices": {"mode": "off"}}}}),
            ):
                res = await _call(ws, method, params)
                assert res["ok"] is False, (method, res)
            read = await _call(ws, "config.get", {"path": "auth.devices.mode"})
            assert "off" not in json.dumps(read.get("payload"))
        # Still required: the token alone from another machine is refused.
        async with websockets.connect(f"ws://{host}/ws", additional_headers=_REMOTE) as ws:
            _challenge, hello = await _connect(ws)
            assert hello["auth"]["devices"] == {"mode": "required", "epoch": 0, "enroll": True}


@pytest.mark.parametrize("method", ["config.set", "config.patch", "config.apply"])
async def test_the_desktop_app_that_spawned_the_gateway_can_stop_requiring_devices(
    paired: Any, tmp_path: Path, method: str
) -> None:
    """The other half of the test above, over the same socket: the spawn secret is the owner.

    Same gateway, same three config RPCs. The connection that proves the
    desktop app's spawn secret turns the mode off, it is saved, and the
    gateway then stops asking for a device; the one beside it that proves
    nothing is still refused while the mode is on.
    """
    get_agent_surface().set_operator_secret("spawn-secret")
    path = tmp_path / "config.toml"
    off: dict[str, Any] = {
        "config.set": {"path": "auth.devices.mode", "value": "off"},
        "config.patch": {"patches": {"auth.devices.mode": "off"}},
    }
    async with _gateway(config_path=path) as (host, _app):
        async with websockets.connect(f"ws://{host}/ws") as unbound:
            _challenge, hello = await _connect(unbound)
            assert hello["auth"]["operator"]["proved"] is False
            if method == "config.apply":
                # The whole config, as the console sends it back, with one value changed.
                shown = (await _call(unbound, "config.get"))["payload"]
                shown["auth"]["devices"]["mode"] = "off"
                off[method] = {"config": shown}
            refused = await _call(unbound, method, off[method])
            # Refused as what it is: a connection nobody vouched for counts as an agent's.
            assert refused["ok"] is False, refused
            assert "auth.devices" in refused["error"]["message"], refused
        async with websockets.connect(f"ws://{host}/ws", additional_headers=_REMOTE) as far:
            _challenge, hello = await _connect(far)
            assert hello["auth"]["devices"]["mode"] == "required"

        async with websockets.connect(f"ws://{host}/ws") as app:
            _challenge, hello = await _connect(app, {"operatorSecret": "spawn-secret"})
            assert hello["auth"]["operator"]["proved"] is True
            done = await _call(app, method, off[method])
            assert done["ok"] is True, done
            read = await _call(app, "config.get", {"path": "auth.devices.mode"})
            assert read["payload"] == "off", read
        with open(path, "rb") as f:
            assert tomllib.load(f)["auth"]["devices"]["mode"] == "off"
        # No longer required: the token alone from another machine is Control again.
        async with websockets.connect(f"ws://{host}/ws", additional_headers=_REMOTE) as far:
            _challenge, hello = await _connect(far)
            payload = hello["payload"] if "payload" in hello else hello
            # With the mode off the hello carries no devices block at all.
            assert "devices" not in payload["auth"]
            assert len(payload["features"]["methods"]) > 10


async def test_a_local_connection_cannot_take_a_device_session(paired: Any) -> None:
    async with _gateway() as (host, _app):
        async with websockets.connect(f"ws://{host}/ws") as ws:
            await _connect(ws)
            refused = await _call(ws, "devices.session.create")
            assert refused["error"]["code"] == "devices.proof_required"


async def test_every_api_route_refuses_the_token_alone_from_another_machine(paired: Any) -> None:
    """Listed from the app's own route table, so a new route is covered when it is added."""
    async with _gateway() as (host, app):
        paths = sorted(
            {
                (method, route.path)
                for route in app.routes
                if isinstance(route, Route) and route.path.startswith("/api/")
                for method in (route.methods or set()) - {"HEAD", "OPTIONS"}
            }
        )
        assert len(paths) > 20
        headers = {"authorization": f"Bearer {_TOKEN}", **_REMOTE}
        exempt = ("/api/v1/artifacts/download/", "/api/v1/hooks/")
        # How a browser comes to hold a device session: past the token, before the
        # device gate, and each refuses on its own (``test_webauthn_devices``).
        pairing = {
            "/api/v1/devices/enroll/complete",
            "/api/v1/devices/session/begin",
            "/api/v1/devices/session/complete",
            "/api/v1/devices/session/end",
        }
        async with httpx.AsyncClient(base_url=f"http://{host}") as http:
            let_through = []
            for method, path in paths:
                url = path.replace("{", "x").replace("}", "").replace(":path", "")
                response = await http.request(method, url, headers=headers)
                refused = response.status_code == 401 and "DEVICE_REQUIRED" in response.text
                if path.startswith(exempt):
                    assert not refused, path  # self-authenticated: their own credential decides
                elif path in pairing:
                    pairing.discard(path)
                    assert not refused, path
                    # This gateway declares no public origin: no browser pairs or signs in.
                    assert response.status_code == 409 or path.endswith("/session/end"), path
                    assert "set-cookie" not in response.headers or "Max-Age=0" in str(
                        response.headers["set-cookie"]
                    )
                elif not refused:
                    let_through.append((method, path, response.status_code))
            assert let_through == []
            assert pairing == set()
            # The same request from this machine is past the device gate.
            local = await http.get("/api/approvals", headers={"authorization": f"Bearer {_TOKEN}"})
            assert "DEVICE_REQUIRED" not in local.text


# ── Operator-only handlers and the browser table ─────────────────────────────

_OPERATOR_MARKERS = ("_require_operator", "_operator_only", "operator_required", "env.agent_")

#: Operator-only methods a browser session may call unsigned, each with its reason.
_SAFE = "the safe direction: it only takes permission or access away"
_READS = "reads, and returns no secret"
_WORKSPACE = "the operator's own flows: no key, no wallet money, no configuration"
_OWN_VIEW = "the operator's own inbox marks: they answer and run nothing"
_UNSIGNED_OPERATOR_METHODS: dict[str, str] = {
    "devices.list": _READS,
    # And the handler refuses a browser's session all the same (``devices.proof_required``).
    "devices.session.revoke": _SAFE,
    "operator.session.list": _READS,
    "usage.cost": _READS,
    "usage.daily": _READS,
    "usage.quota": _READS,
    "activity.inbox": _READS,
    "activity.timeline": _READS,
    "sessions.diff_notes.get": _READS,
    "activity.mark_read": _OWN_VIEW,
    "mcp.disconnect": _SAFE,
    "operator.session.forget": _SAFE,
    "operator.session.revoke": _SAFE,
    "operator.session.revoke_all": _SAFE,
    "trading.bracket.pause": _SAFE,
    "trading.bracket.reject": _SAFE,
    "trading.bracket.stop": _SAFE,
    "trading.dca.pause": _SAFE,
    "trading.dca.reject": _SAFE,
    "trading.dca.stop": _SAFE,
    "trading.orders.reject": _SAFE,
    "trading.trigger.pause": _SAFE,
    "trading.trigger.reject": _SAFE,
    "trading.trigger.stop": _SAFE,
    "wallet.lock": _SAFE,
    "work.change.discard": _SAFE,
    "work.stop": _SAFE,
    "flows.create": _WORKSPACE,
    "flows.delete": _WORKSPACE,
    "flows.import_png": _WORKSPACE,
    "flows.restore": _WORKSPACE,
    "flows.run": _WORKSPACE,
    "flows.save": _WORKSPACE,
    "flows.stop": _WORKSPACE,
    "flows.upload": _WORKSPACE,
}


def _operator_only_methods() -> set[str]:
    """Methods whose handler refuses an agent: found in the source, by decorator and body."""
    import ast

    found: set[str] = set()
    root = Path(devices_mod.__file__).parent
    for path in sorted(root.glob("rpc_*.py")):
        source = path.read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, ast.AsyncFunctionDef | ast.FunctionDef):
                continue
            names = [
                dec.args[0].value
                for dec in node.decorator_list
                if isinstance(dec, ast.Call)
                and isinstance(dec.func, ast.Attribute)
                and dec.func.attr == "method"
                and dec.args
                and isinstance(dec.args[0], ast.Constant)
                and isinstance(dec.args[0].value, str)
            ]
            text = ast.get_source_segment(source, node) or ""
            decorators = " ".join(ast.unparse(dec) for dec in node.decorator_list)
            if names and any(marker in text + decorators for marker in _OPERATOR_MARKERS):
                found.update(names)
    return found


def test_operator_only_methods_are_signed_for_a_browser_session() -> None:
    """What an agent may never call, a browser session may call only with a signature.

    The exceptions are named one by one, each with why
    (``_UNSIGNED_OPERATOR_METHODS``); a new operator-only method is signed
    for a browser until somebody argues otherwise there.
    """
    operator_only = _operator_only_methods()
    assert {"wallet.export", "wallet.unlock", "trading.orders.approve"} <= operator_only
    assert operator_only <= set(get_dispatcher().methods())
    table = DEVICE_METHOD_CLASSES["device_session"]
    unsigned = {m for m in operator_only if table.get(m) not in {"signed", "refused"}}
    assert unsigned == set(_UNSIGNED_OPERATOR_METHODS)


def test_a_browser_signs_every_request_that_carries_a_channel_entry() -> None:
    """An entry can hold the channel's token: checking one is signed like writing one."""
    table = DEVICE_METHOD_CLASSES["device_session"]
    assert table["onboarding.channel.upsert"] == "signed"
    assert table["onboarding.channel.probe"] == "signed"
    # The desktop app's device key is not a browser session.
    assert DEVICE_METHOD_CLASSES["device"]["onboarding.channel.probe"] == "session"


def test_a_device_is_the_operator_origin_a_remote_token_was() -> None:
    """Steering and setup read the origin; a device gets what ``remote`` got."""
    from agentos.gateway.rpc_sessions import _operator_origin

    def origin(via: str | None, hint: dict[str, Any], *, signed: Any = None) -> Any:
        access = AccessContext(
            surface=ConnectionSurface.CONTROL,
            admitted=True,
            credential_verified=True,
            operator_via=via,
        )
        found = _operator_origin(RpcContext(conn_id="t", access=access, signed=signed), hint)
        return None if found is None else found.surface

    for hint in ({}, {"caller_kind": "cli"}, {"channel_kind": "cli"}):
        assert origin("device", hint) == origin("remote", hint)
        # A browser's passkey session is the operator only on a signed send.
        assert origin("device_session", hint, signed=object()) == origin("remote", hint)
        assert origin("device_session", hint) is None
    assert origin("device", {}) == "console"
    assert origin(None, {}) is None


def test_an_unlock_does_not_take_a_device_out_of_its_method_table() -> None:
    from types import SimpleNamespace

    from agentos.gateway.websocket import _grant_operator

    def granted(via: str | None) -> str | None:
        access = AccessContext(
            surface=ConnectionSurface.CONTROL,
            admitted=True,
            credential_verified=True,
            operator_via=via,
        )
        conn = SimpleNamespace(access=access)
        _grant_operator(conn)  # type: ignore[arg-type]
        return conn.access.operator_via

    assert granted(None) == "proof"
    assert granted("device") == "device"
    assert granted("device_session") == "device_session"


# ── Pairing (codes, the enroll surface, the RPCs) ────────────────────────────


def test_a_pairing_code_is_spent_once_and_expires() -> None:
    now = [100.0]
    codes = PairingCodes(clock=lambda: now[0])
    code, ttl = codes.mint("  My  phone ")
    assert (len(code), ttl) == (8, PAIRING_CODE_TTL_S)
    # Typed the way a person types it.
    assert codes.redeem(f" {code[:4].lower()}-{code[4:].lower()} ") == "My phone"
    assert codes.redeem(code) is None

    late, _ = codes.mint()
    now[0] += PAIRING_CODE_TTL_S
    assert codes.redeem(late) is None

    first, _ = codes.mint("a")
    second, _ = codes.mint("b")
    assert codes.redeem(first) is None  # a new code voids the old one
    assert codes.redeem(second) == "b"
    assert codes.redeem(None) is None


def test_five_wrong_codes_void_the_live_one_whoever_typed_them() -> None:
    codes = PairingCodes()
    code, _ = codes.mint()
    for _ in range(PAIRING_MAX_WRONG - 1):
        assert codes.redeem("AAAAAAAA" if code != "AAAAAAAA" else "BBBBBBBB") is None
    assert codes.live()
    assert codes.redeem("too-short") is None
    assert not codes.live()
    assert codes.redeem(code) is None


class _FakeVault:
    def __init__(self, vault: _Vault) -> None:
        self._vault = vault
        self.operator_locked = False

    def verify_password(self, password: str) -> None:
        if password != "hunter2":
            raise ValueError("wrong password")

    def unlock(self, password: str) -> None:
        self.verify_password(password)
        self._vault.unlocked = True

    def ledger_seal_key(self) -> bytes | None:
        return self._vault()


@pytest.fixture
def host(paired: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """A gateway whose host terminal holds the operator file, and whose app the spawn secret."""
    from agentos.gateway import rpc_devices

    registry, key, device, vault = paired
    monkeypatch.setattr(rpc_devices, "_vault", lambda: _FakeVault(vault))
    surface = get_agent_surface()
    surface.set_operator_secret("spawn-secret")
    surface.add_operator_secret("file-secret")
    return registry, key, device, vault


async def test_pairing_end_to_end(host: Any) -> None:
    registry, _key, _device, _vault = host
    new = _Key()
    pubkey = base64.b64encode(new.public).decode()
    async with _gateway() as (addr, _app):
        # The owner's terminal on the host asks for a code, with the vault password.
        async with websockets.connect(f"ws://{addr}/ws") as cli:
            _c, hello = await _connect(cli, {"operatorSecret": "file-secret"})
            assert hello["auth"]["operator"]["proved"] is True
            for params, code in (
                ({"label": "phone"}, "devices.password_required"),
                ({"label": "phone", "password": "nope"}, "devices.password_wrong"),
            ):
                assert (await _call(cli, "devices.pair.mint", params))["error"]["code"] == code
            minted = await _call(
                cli, "devices.pair.mint", {"label": "phone", "password": "hunter2"}
            )
            assert minted["ok"] is True, minted
            code = minted["payload"]["code"]
            assert minted["payload"]["expiresInMs"] == int(PAIRING_CODE_TTL_S * 1000)

        # The new device, somewhere else, with the gateway token and the code.
        async with websockets.connect(f"ws://{addr}/ws", additional_headers=_REMOTE) as ws:
            _c, hello = await _connect(ws)
            assert hello["auth"]["devices"]["enroll"] is True
            wrong = await _call(
                ws, "devices.enroll.complete", {"code": "AAAAAAAA", "pubkey": pubkey}
            )
            assert wrong["error"]["code"] == "devices.code_invalid"
            bad_key = await _call(ws, "devices.enroll.complete", {"code": code, "pubkey": "AAAA"})
            assert bad_key["error"]["code"] == "devices.key_format"
            done = await _call(ws, "devices.enroll.complete", {"code": code, "pubkey": pubkey})
            assert done["ok"] is True, done
            device_id = done["payload"]["deviceId"]
            assert done["payload"]["gatewayId"] == registry.gateway_id()
            assert done["payload"]["label"] == "phone"
            again = await _call(ws, "devices.enroll.complete", {"code": code, "pubkey": pubkey})
            assert again["error"]["code"] == "devices.code_invalid"

        # It connects again and signs: the operator, from another machine.
        async with websockets.connect(f"ws://{addr}/ws", additional_headers=_REMOTE) as ws:
            _c, hello = await _connect(ws, sign=_signer(new, device_id))
            assert hello["auth"]["operator"]["proved"] is True
            listed = await _call(ws, "devices.list")
            mine = [d for d in listed["payload"]["devices"] if d["current"]]
            assert [d["deviceId"] for d in mine] == [device_id]
            assert len(listed["payload"]["devices"]) == 2
            # Pairing another device takes a signed request; a paired device never enrolls.
            unsigned = await _call(ws, "devices.pair.mint", {"label": "tablet"})
            assert unsigned["error"]["code"] == "device.signature_required"
            refused = await _call(ws, "devices.enroll.complete", {"deviceId": device_id})
            assert refused["error"]["details"] == {"code": "DEVICE_METHOD_REFUSED"}
            # Revoking only takes access away, so it needs no signature.
            unknown = await _call(ws, "devices.revoke", {"deviceId": "0" * 16})
            assert unknown["error"]["code"] == "devices.operator_required"

            # The host revokes it: its socket closes.
            async with websockets.connect(f"ws://{addr}/ws") as cli:
                await _connect(cli, {"operatorSecret": "file-secret"})
                gone = await _call(cli, "devices.revoke", {"deviceId": device_id})
                assert gone["payload"] == {"revoked": device_id, "epoch": 1}
                missing = await _call(cli, "devices.revoke", {"deviceId": device_id})
                assert missing["error"]["code"] == "devices.unknown"
            with pytest.raises(websockets.ConnectionClosed):
                await asyncio.wait_for(ws.recv(), timeout=5)


async def test_the_desktop_app_mints_without_the_password_and_nobody_else_does(host: Any) -> None:
    async with _gateway() as (addr, _app):
        async with websockets.connect(f"ws://{addr}/ws") as app:
            await _connect(app, {"operatorSecret": "spawn-secret"})
            assert (await _call(app, "devices.pair.mint", {"label": "phone"}))["ok"] is True
        # No secret: unbound, so not the owner.
        async with websockets.connect(f"ws://{addr}/ws") as anon:
            await _connect(anon)
            for method in ("devices.pair.mint", "devices.list", "devices.revoke"):
                refused = await _call(anon, method, {"password": "hunter2", "deviceId": "x"})
                assert refused["error"]["code"] == "devices.operator_required", method
        # An agent's shell is running: the operator file no longer proves the owner.
        with get_agent_surface().exec_window("agent:main:s1"):
            async with websockets.connect(f"ws://{addr}/ws") as shell:
                await _connect(shell, {"operatorSecret": "file-secret"})
                refused = await _call(shell, "devices.pair.mint", {"password": "hunter2"})
                assert refused["error"]["code"] == "devices.operator_required"


async def test_a_code_is_not_minted_while_the_vault_is_locked(host: Any) -> None:
    _registry_, _key, _device, vault = host
    vault.unlocked = False
    async with _gateway() as (addr, _app):
        async with websockets.connect(f"ws://{addr}/ws") as app:
            await _connect(app, {"operatorSecret": "spawn-secret"})
            refused = await _call(app, "devices.pair.mint", {})
            assert refused["error"]["code"] == "devices.vault_locked"


async def test_the_password_asked_for_a_code_opens_a_vault_not_open_yet(host: Any) -> None:
    """After a restart the vault is shut until first use: pairing is a use, not a refusal."""

    _registry_, _key, _device, vault = host
    vault.unlocked = False
    async with _gateway() as (addr, _app):
        async with websockets.connect(f"ws://{addr}/ws") as cli:
            await _connect(cli, {"operatorSecret": "file-secret"})
            minted = await _call(cli, "devices.pair.mint", {"password": "hunter2"})
            assert minted["ok"] is True, minted
            assert vault.unlocked is True


async def test_a_vault_the_owner_locked_stays_locked_for_a_code(
    host: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.gateway import rpc_devices

    _registry_, _key, _device, vault = host
    vault.unlocked = False
    fake = _FakeVault(vault)
    fake.operator_locked = True
    monkeypatch.setattr(rpc_devices, "_vault", lambda: fake)
    async with _gateway() as (addr, _app):
        async with websockets.connect(f"ws://{addr}/ws") as cli:
            await _connect(cli, {"operatorSecret": "file-secret"})
            refused = await _call(cli, "devices.pair.mint", {"password": "hunter2"})
            assert refused["error"]["code"] == "devices.vault_locked"
            assert "agentos wallet unlock" in refused["error"]["message"]
            assert vault.unlocked is False


async def test_a_device_can_be_paired_before_devices_are_required(host: Any) -> None:
    """Pair first, turn the mode on after: with ``off`` the remote token is still Control."""
    new = _Key()
    async with _gateway(mode="off") as (addr, _app):
        async with websockets.connect(f"ws://{addr}/ws") as app:
            await _connect(app, {"operatorSecret": "spawn-secret"})
            code = (await _call(app, "devices.pair.mint", {}))["payload"]["code"]
        async with websockets.connect(f"ws://{addr}/ws", additional_headers=_REMOTE) as ws:
            await _connect(ws)
            done = await _call(
                ws,
                "devices.enroll.complete",
                {"code": code, "pubkey": base64.b64encode(new.public).decode()},
            )
            assert done["ok"] is True, done


async def test_the_owners_name_for_a_device_wins(host: Any) -> None:
    """The list is what the owner reads to pick a device to revoke: they name it."""

    async def pair(minted: dict[str, Any], asked: dict[str, Any]) -> str:
        async with _gateway() as (addr, _app):
            async with websockets.connect(f"ws://{addr}/ws") as app:
                await _connect(app, {"operatorSecret": "spawn-secret"})
                code = (await _call(app, "devices.pair.mint", minted))["payload"]["code"]
            async with websockets.connect(f"ws://{addr}/ws", additional_headers=_REMOTE) as ws:
                await _connect(ws)
                pubkey = base64.b64encode(_Key().public).decode()
                done = await _call(
                    ws, "devices.enroll.complete", {"code": code, "pubkey": pubkey, **asked}
                )
                return str(done["payload"]["label"])

    assert await pair({"label": "Ana's phone"}, {"label": "Owner's MacBook"}) == "Ana's phone"
    assert await pair({}, {"label": "work laptop"}) == "work laptop"
    assert await pair({}, {}) == "Device"


async def test_a_key_that_cannot_be_paired_does_not_spend_the_code(host: Any) -> None:
    registry, key, _device, _vault = host
    revoked = _Key()
    registry.revoke(registry.add(label="old", pubkey=revoked.public).device_id)
    off_curve = b"\x04" + b"\x01" * 64

    def b64(raw: bytes) -> str:
        return base64.b64encode(raw).decode()

    async with _gateway() as (addr, _app):
        async with websockets.connect(f"ws://{addr}/ws") as app:
            await _connect(app, {"operatorSecret": "spawn-secret"})
            code = (await _call(app, "devices.pair.mint", {"label": "phone"}))["payload"]["code"]
        async with websockets.connect(f"ws://{addr}/ws", additional_headers=_REMOTE) as ws:
            await _connect(ws)
            for pubkey, expected in (
                (key.public, "devices.already_paired"),
                (revoked.public, "devices.key_revoked"),
                (off_curve, "devices.key_format"),
            ):
                refused = await _call(
                    ws, "devices.enroll.complete", {"code": code, "pubkey": b64(pubkey)}
                )
                assert refused["error"]["code"] == expected
            # Without the code, nothing is said about the key: a wrong guess, counted.
            blind = await _call(
                ws, "devices.enroll.complete", {"code": "AAAAAAAA", "pubkey": b64(key.public)}
            )
            assert blind["error"]["code"] == "devices.code_invalid"
            # The code is still good for a key that can be paired.
            done = await _call(
                ws, "devices.enroll.complete", {"code": code, "pubkey": b64(_Key().public)}
            )
            assert done["ok"] is True, done
            assert done["payload"]["label"] == "phone"


def test_a_full_list_or_a_locked_vault_does_not_spend_the_code(tmp_path: Path) -> None:
    vault = _Vault()
    registry = DeviceRegistry(path=tmp_path / "wallets" / "devices.json", seal_key=vault)
    for index in range(MAX_DEVICES):
        registry.add(label=f"d{index}", pubkey=_Key().public)
    codes = PairingCodes()
    code, _ = codes.mint()
    new = _Key()

    def check() -> None:
        registry.check_pairable(new.public)

    with pytest.raises(DevicePairingError) as full:
        codes.redeem(code, before_spending=check)
    assert full.value.code == "devices.full"
    vault.unlocked = False
    with pytest.raises(DeviceRegistryLockedError):
        codes.redeem(code, before_spending=check)
    assert codes.live()
    assert codes.redeem(code) == ""


async def test_a_connection_that_may_only_pair_is_told_nothing_about_the_machine(
    host: Any,
) -> None:
    async with _gateway() as (addr, _app):
        async with websockets.connect(f"ws://{addr}/ws", additional_headers=_REMOTE) as ws:
            _c, hello = await _connect(ws)
            payload = hello["payload"] if "payload" in hello else hello
            assert payload["auth"]["devices"]["enroll"] is True
            assert payload["features"] == {
                "methods": ["devices.enroll.complete", "devices.pair.request"],
                "events": [],
                "capabilities": [],
            }
            assert payload["snapshot"]["config_path"] is None
            assert payload["snapshot"]["state_dir"] is None
        async with websockets.connect(f"ws://{addr}/ws") as local:
            _c, hello = await _connect(local, {"operatorSecret": "spawn-secret"})
            payload = hello["payload"] if "payload" in hello else hello
            assert len(payload["features"]["methods"]) > 10


async def test_the_operator_file_counts_only_on_the_gateways_machine(host: Any) -> None:
    """A copied ``operator.secret`` from another machine neither mints nor revokes."""
    _registry_, _key, device, _vault = host
    async with _gateway(mode="off") as (addr, _app):
        async with websockets.connect(f"ws://{addr}/ws", additional_headers=_REMOTE) as far:
            await _connect(far, {"operatorSecret": "file-secret"})
            for method, params in (
                ("devices.pair.mint", {"password": "hunter2"}),
                ("devices.revoke", {"deviceId": device.device_id}),
            ):
                refused = await _call(far, method, params)
                assert refused["error"]["code"] == "devices.operator_required", method
        async with websockets.connect(f"ws://{addr}/ws") as near:
            await _connect(near, {"operatorSecret": "file-secret"})
            gone = await _call(near, "devices.revoke", {"deviceId": device.device_id})
            assert gone["ok"] is True, gone


@pytest.mark.skipif(os.name == "nt", reason="needs POSIX mode bits to make the write fail")
async def test_a_revocation_that_was_not_saved_is_an_error_to_the_caller(host: Any) -> None:
    registry, _key, device, _vault = host
    folder = registry._path.parent
    async with _gateway() as (addr, _app):
        async with websockets.connect(f"ws://{addr}/ws") as app:
            await _connect(app, {"operatorSecret": "spawn-secret"})
            folder.chmod(0o500)
            try:
                gone = await _call(app, "devices.revoke", {"deviceId": device.device_id})
            finally:
                folder.chmod(0o700)
            assert gone["error"]["code"] == "devices.revoke_not_persisted"
            assert "restarts" in gone["error"]["message"]
    assert registry.standing(device.device_id) is None


def test_only_request_and_enroll_have_the_enroll_audience() -> None:
    from agentos.gateway.access import ENROLL_RPC_METHODS
    from agentos.gateway.access import ConnectionSurface as Surface

    registry = get_dispatcher()
    enroll = {
        name
        for name in registry.methods()
        if Surface.ENROLL in registry.get_entry(name).audiences  # type: ignore[union-attr]
    }
    assert enroll == set(ENROLL_RPC_METHODS) == {"devices.enroll.complete", "devices.pair.request"}


def test_pending_pairing_expiry_capacity_and_code_scope() -> None:
    now = [42.0]
    codes = PairingCodes(clock=lambda: now[0])
    key = _Key().public
    first = codes.request(key, "phone")
    assert first["expiresInMs"] == 300000
    now[0] += 300
    assert codes.pending() == []
    with pytest.raises(DevicePairingError, match="expired"):
        codes.decide(first["requestId"], approve=True)
    for _ in range(MAX_DEVICES):
        codes.request(key, "phone")
    with pytest.raises(DevicePairingError, match="Too many"):
        codes.request(key, "another")
    rejected, approved, *_ = codes.pending()
    codes.decide(rejected["requestId"], approve=False)
    with pytest.raises(DevicePairingError):
        codes.decide(rejected["requestId"], approve=True)
    issued = codes.decide(approved["requestId"], approve=True)
    assert issued is not None
    code, _ = issued
    assert codes.redeem(code) is None  # Browser path cannot redeem a bound code.
    assert codes.redeem(code, pubkey=_Key().public) is None
    assert codes.redeem(code, pubkey=key) == "phone"
    assert codes.redeem(code, pubkey=key) is None
    unbound, _ = codes.mint("regular")
    assert codes.redeem(unbound) == "regular"
    codes.reset()
    assert codes.pending() == []


async def test_requested_pairing_needs_host_approval_and_matching_enrollment(host: Any) -> None:
    registry, _, _, _ = host
    key = _Key()
    public = base64.b64encode(key.public).decode()
    async with (
        _gateway() as (addr, _app),
        websockets.connect(f"ws://{addr}/ws", additional_headers=_REMOTE) as remote,
        websockets.connect(f"ws://{addr}/ws") as owner,
    ):
        await _connect(remote)
        await _connect(owner, {"operatorSecret": "file-secret"})
        invalid = await _call(remote, "devices.pair.request", {"pubkey": "AAAA"})
        assert invalid["error"]["code"] == "devices.key_format"
        response = await _call(
            remote, "devices.pair.request", {"pubkey": public, "label": "tablet"}
        )
        assert response["ok"], response
        entry = response["payload"]
        target = {"requestId": entry["requestId"]}
        assert registry.get(entry["deviceId"]) is None
        for method in ("devices.pair.list", "devices.pair.approve", "devices.pair.reject"):
            assert not (await _call(remote, method, target))["ok"]
        listed = await _call(owner, "devices.pair.list")
        assert listed["payload"]["requests"][0]["deviceId"] == entry["deviceId"]
        denied = await _call(owner, "devices.pair.approve", target)
        assert denied["error"]["code"] == "devices.password_required"
        approved = await _call(owner, "devices.pair.approve", {**target, "password": "hunter2"})
        code = approved["payload"]["code"]
        assert registry.get(entry["deviceId"]) is None
        repeat = await _call(owner, "devices.pair.reject", target)
        assert repeat["error"]["code"] == "devices.request_unknown"
        wrong = await _call(
            remote,
            "devices.enroll.complete",
            {"code": code, "pubkey": base64.b64encode(_Key().public).decode()},
        )
        assert wrong["error"]["code"] == "devices.code_invalid"
        done = await _call(remote, "devices.enroll.complete", {"code": code, "pubkey": public})
        assert done["payload"]["deviceId"] == entry["deviceId"]
        assert done["payload"]["label"] == "tablet"
        assert registry.get(entry["deviceId"]) is not None


def _scoped_signer(key, device_id, token):
    def sign(challenge):
        message = devices_mod.token_connect_message(
            challenge["gatewayId"], challenge["nonce"], device_id, token, "", ""
        )
        return {"deviceId": device_id, "signature": key.sign(message)}

    return sign


async def test_pair_by_code_then_connect_without_gateway_secret(host):
    registry, _, other, _ = host
    new = _Key()
    code, _ = get_pairing_codes().mint("phone")
    async with _gateway() as (addr, _app):
        url = f"ws://{addr}/ws"
        async with websockets.connect(url, additional_headers=_REMOTE) as ws:
            _, hello = await _connect(ws, {"token": "pair:" + code})
            assert hello["auth"]["devices"]["enroll"]
            assert "device_token" not in hello["auth"]
            assert not (await _call(ws, "devices.list"))["ok"]
            paired = await _call(
                ws,
                "devices.enroll.complete",
                {"code": code, "pubkey": base64.b64encode(new.public).decode()},
            )
            assert paired["ok"], paired
            device_id = paired["payload"]["deviceId"]
            token = paired["payload"]["device_token"]
            assert token.startswith("dt1_") and token != _TOKEN
        async with websockets.connect(url, additional_headers=_REMOTE) as ws:
            _, denied = await _connect(ws, {"token": "pair:" + code})
            assert not denied["ok"]
        async with websockets.connect(url, additional_headers=_REMOTE) as ws:
            _, hello = await _connect(
                ws, {"token": token}, sign=_scoped_signer(new, device_id, token)
            )
            assert hello["auth"]["device_token"] == token
            assert hello["auth"]["operator"]["proved"]
            assert token not in str(await _call(ws, "devices.list"))
            session = (await _call(ws, "devices.session.create"))["payload"]["session"]
            unrelated, _ = registry.sessions.mint(other.device_id)
            headers = {"authorization": f"Bearer {token}", **_REMOTE}
            async with httpx.AsyncClient(base_url=f"http://{addr}") as http:
                for value, status in [(session, 200), (unrelated, 401), ("", 401)]:
                    res = await http.post(
                        "/api/v1/rpc",
                        json={"method": "health", "params": {}},
                        headers={**headers, DEVICE_SESSION_HEADER: value},
                    )
                    assert res.status_code == status, res.text
                assert (
                    await http.get("/metrics", headers={**headers, DEVICE_SESSION_HEADER: session})
                ).status_code != 200


async def test_host_rotates_and_suspends_only_one_device(host):
    registry, key, device, _ = host
    other_key = _Key()
    other = registry.add(label="other", pubkey=other_key.public)
    target = {"deviceId": device.device_id}
    other_token = other.token(_TOKEN, registry.gateway_id())
    async with _gateway() as (addr, _app):
        url = f"ws://{addr}/ws"
        async with (
            websockets.connect(url) as owner,
            websockets.connect(url, additional_headers=_REMOTE) as ws,
        ):
            await _connect(owner, {"operatorSecret": "file-secret"})
            _, hello = await _connect(ws, sign=_signer(key, device.device_id))
            old = hello["auth"]["device_token"]
            assert not (await _call(ws, "devices.token.rotate", target))["ok"]
            assert not (await _call(ws, "devices.token.revoke", target))["ok"]
            session = (await _call(ws, "devices.session.create"))["payload"]["session"]
            changed = await _call(owner, "devices.token.rotate", target)
            assert changed["ok"], changed
            fresh = changed["payload"]["device_token"]
            assert fresh != old and registry.resolve_session(session) is None
            await asyncio.wait_for(ws.wait_closed(), timeout=5)
            for bearer, sign in [
                (old, _scoped_signer(key, device.device_id, old)),
                (fresh, None),
                (fresh, _signer(key, device.device_id)),
                (fresh, _scoped_signer(other_key, other.device_id, fresh)),
            ]:
                async with websockets.connect(url, additional_headers=_REMOTE) as wrong:
                    _, refusal = await _connect(wrong, {"token": bearer}, sign=sign)
                    assert not refusal["ok"]
            async with websockets.connect(url, additional_headers=_REMOTE) as renewed:
                _, hello = await _connect(
                    renewed, {"token": fresh}, sign=_scoped_signer(key, device.device_id, fresh)
                )
                assert hello["auth"]["operator"]["proved"]
                assert (await _call(owner, "devices.token.revoke", target))["ok"]
                await asyncio.wait_for(renewed.wait_closed(), timeout=5)
            assert device.token(_TOKEN, registry.gateway_id()) is None
            assert other.token(_TOKEN, registry.gateway_id()) == other_token
            assert registry.get(device.device_id) is device
            async with websockets.connect(url, additional_headers=_REMOTE) as suspended:
                _, refusal = await _connect(
                    suspended, {"token": fresh}, sign=_scoped_signer(key, device.device_id, fresh)
                )
                assert not refusal["ok"]


def test_token_change_is_durable_and_rolls_back_failed_writes(host, tmp_path, monkeypatch):
    registry, _key, device, vault = host
    registry.change_token(device.device_id, revoke=False)
    token = device.token(_TOKEN, registry.gateway_id())
    path = tmp_path / "wallets" / "devices.json"
    assert token not in path.read_text()
    again = DeviceRegistry(path=path, seal_key=vault)
    assert again.state() == "verified"
    assert again.get(device.device_id).token(_TOKEN, again.gateway_id()) == token
    monkeypatch.setattr(again, "_write", lambda seal_key: False)
    with pytest.raises(devices_mod.DeviceRegistryWriteError):
        again.change_token(device.device_id, revoke=True)
    assert again.get(device.device_id).token(_TOKEN, again.gateway_id()) == token
    assert again.epoch == registry.epoch


def test_admission_probes_do_not_spend_the_live_code():
    codes = devices_mod.PairingCodes()
    code, _ = codes.mint("phone")
    for _ in range(PAIRING_MAX_WRONG + 1):
        assert not codes.admits_enrollment("invalid")
    assert codes.admits_enrollment(code)
    assert codes.redeem(code) == "phone"


@pytest.mark.parametrize("suspend", [True, False])
async def test_generation_changes_while_hello_is_in_flight(host, monkeypatch, suspend):
    from starlette.websockets import WebSocket

    from agentos.gateway.websocket import disconnect_device_credentials

    registry, key, device, _ = host
    send = WebSocket.send_text

    async def rotate_during_hello(self, text):
        if json.loads(text).get("type") == "hello-ok":
            registry.change_token(device.device_id, revoke=suspend)
            disconnect_device_credentials(device.device_id)
        await send(self, text)

    monkeypatch.setattr(WebSocket, "send_text", rotate_during_hello)
    async with (
        _gateway() as (addr, _app),
        websockets.connect(f"ws://{addr}/ws", additional_headers=_REMOTE) as ws,
    ):
        _, hello = await _connect(ws, sign=_signer(key, device.device_id))
        assert hello["type"] == "hello-ok"
        await asyncio.wait_for(ws.wait_closed(), timeout=3)
        assert ws.close_code == 1008
