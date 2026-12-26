"""``agentos devices`` and the CLI's device key."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import socket
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from typer.testing import CliRunner

from agentos.cli import device_key
from agentos.cli.devices_cmd import app
from agentos.cli.gateway_client import AGENT_TOKEN_ENV, GatewayClient, GatewayRPCError
from agentos.gateway.agent_surface import get_agent_surface
from agentos.gateway.app import create_gateway_app
from agentos.gateway.config import AuthConfig, DevicesConfig, GatewayConfig
from agentos.gateway.devices import (
    DeviceRegistry,
    connect_message,
    get_device_registry,
    get_pairing_codes,
    verify_p256,
)
from agentos.gateway.protocol import MAX_PAYLOAD_BYTES
from agentos.gateway.ws_transport import GatewayWebSocketProtocol

_TOKEN = "correct-horse-battery-staple-0123456789"
runner = CliRunner()


@pytest.fixture(autouse=True)
def _key_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "client" / "wallets" / "cli-device.json"
    monkeypatch.setattr(device_key, "key_path", lambda: path)
    monkeypatch.delenv(AGENT_TOKEN_ENV, raising=False)
    monkeypatch.setattr("agentos.cli.gateway_client.agent_session_marker", lambda: None)
    return path


def test_the_key_is_made_once_and_kept_private(_key_home: Path) -> None:
    first = device_key.ensure_key()
    if os.name != "nt":  # Windows has no owner-only mode bits to read back
        assert _key_home.stat().st_mode & 0o777 == 0o600
    assert device_key.ensure_key()["private_key"] == first["private_key"]
    raw = base64.b64decode(device_key.public_key_b64(first))
    assert len(raw) == 65 and raw[0] == 0x04
    assert len(device_key.device_id(first)) == 16


def test_the_cli_signs_only_for_a_gateway_that_paired_it() -> None:
    key = device_key.ensure_key()
    assert device_key.connect_proof("gw-1", "nonce") is None
    device_key.remember_gateway("gw-1", url="wss://box.example/ws", epoch=2)
    proof = device_key.connect_proof("gw-1", "nonce")
    assert proof is not None and proof["deviceId"] == device_key.device_id(key)
    signature = base64.urlsafe_b64decode(proof["signature"] + "==")
    public = base64.b64decode(device_key.public_key_b64(key))
    assert verify_p256(public, connect_message("gw-1", "nonce"), signature)
    assert not verify_p256(public, connect_message("gw-2", "nonce"), signature)
    assert device_key.connect_proof("gw-2", "nonce") is None
    assert device_key.connect_proof("gw-1", "") is None
    assert device_key.forget_gateway("gw-1") is True
    assert device_key.connect_proof("gw-1", "nonce") is None


def test_the_cli_signs_only_at_the_address_it_was_paired_at() -> None:
    """A server it was pointed at by mistake could relay the real gateway's challenge."""
    device_key.ensure_key()
    device_key.remember_gateway("gw-1", url="wss://Box.Example/ws", epoch=0)
    assert device_key.paired_host("gw-1") == "box.example"
    assert device_key.paired_host("gw-2") is None
    assert device_key.connect_proof("gw-1", "nonce", url="ws://box.example:18789/ws") is not None
    assert device_key.connect_proof("gw-1", "nonce", url="wss://evil.example/ws") is None
    assert device_key.connect_proof("gw-1", "nonce", url="not a url") is None


def test_the_key_file_is_owner_only_on_windows_before_it_has_its_name(
    _key_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not run on Windows here: this checks the ACL is set on the temp file, and that
    a key whose ACL cannot be set is never written under its real name."""
    seen: list[tuple[Path, bool]] = []
    monkeypatch.setattr(device_key, "_IS_WINDOWS", True)
    monkeypatch.setattr(
        device_key, "_restrict_windows_acl", lambda p: seen.append((p, _key_home.exists()))
    )
    device_key.ensure_key()
    assert len(seen) == 1 and seen[0][0] != _key_home and seen[0][1] is False
    assert _key_home.exists()

    _key_home.unlink()

    def refuse(_path: Path) -> None:
        raise OSError("icacls failed")

    monkeypatch.setattr(device_key, "_restrict_windows_acl", refuse)
    with pytest.raises(OSError, match="icacls"):
        device_key.ensure_key()
    assert not _key_home.exists()
    assert list(_key_home.parent.iterdir()) == []


def test_a_new_key_replaces_a_revoked_one_and_its_pairings() -> None:
    old = device_key.ensure_key()
    device_key.remember_gateway("gw-1", url="wss://box.example/ws", epoch=0)
    fresh, forgotten = device_key.new_key()
    assert forgotten == 1
    assert device_key.device_id(fresh) != device_key.device_id(old)
    assert device_key.paired_gateways() == {}
    assert device_key.ensure_key()["private_key"] == fresh["private_key"]


def test_a_fresh_key_touches_nothing_until_it_is_adopted() -> None:
    old = device_key.ensure_key()
    device_key.remember_gateway("gw-1", url="wss://box.example/ws", epoch=0)
    fresh = device_key.fresh_key()
    assert device_key.device_id(fresh) != device_key.device_id(old)
    assert device_key.ensure_key()["private_key"] == old["private_key"]
    assert set(device_key.paired_gateways()) == {"gw-1"}
    assert device_key.adopt(fresh) == 1
    assert device_key.ensure_key()["private_key"] == fresh["private_key"]
    assert device_key.paired_gateways() == {}


def test_enroll_with_a_new_key_keeps_the_old_one_until_the_gateway_pairs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import typer

    from agentos.cli import devices_cmd

    old = device_key.ensure_key()
    device_key.remember_gateway("gw-other", url="wss://other.example/ws", epoch=0)
    sent: list[str] = []
    answer: dict[str, Any] = {}

    def call(method: str, params: dict[str, Any], **_kw: Any) -> dict[str, Any]:
        sent.append(params["pubkey"])
        if not answer:
            # As `_call` does when the gateway refuses (a wrong or expired code).
            raise typer.Exit(1)
        return answer

    monkeypatch.setattr(devices_cmd, "_call", call)
    args = ["enroll", "--new-key", "--code", "ABCD-EFGH", "--gateway-url", "wss://box.example/ws"]
    assert runner.invoke(app, args).exit_code == 1
    assert sent[0] != device_key.public_key_b64(old)
    assert device_key.ensure_key()["private_key"] == old["private_key"]
    assert set(device_key.paired_gateways()) == {"gw-other"}

    answer.update({"gatewayId": "gw-1", "deviceId": "d1", "label": "laptop", "epoch": 2})
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    assert device_key.public_key_b64(device_key.ensure_key()) == sent[1] != sent[0]
    assert device_key.paired_gateways() == {"gw-1": {"url": "wss://box.example/ws", "epoch": 2}}
    assert "1 other pairing(s)" in result.output


def test_the_cli_never_signs_from_an_agents_session(monkeypatch: pytest.MonkeyPatch) -> None:
    device_key.ensure_key()
    device_key.remember_gateway("gw-1", url="wss://box.example/ws", epoch=0)
    monkeypatch.setenv(AGENT_TOKEN_ENV, "agent-token")
    assert device_key.connect_proof("gw-1", "nonce") is None
    monkeypatch.delenv(AGENT_TOKEN_ENV)
    monkeypatch.setattr("agentos.cli.gateway_client.agent_session_marker", lambda: "agent:main")
    assert device_key.connect_proof("gw-1", "nonce") is None


def test_an_epoch_that_goes_back_is_noticed() -> None:
    device_key.ensure_key()
    device_key.remember_gateway("gw-1", url="wss://box.example/ws", epoch=3)
    assert device_key.note_epoch("gw-1", 3) is None
    assert device_key.note_epoch("gw-1", 5) is None
    assert device_key.paired_gateways()["gw-1"]["epoch"] == 5
    assert device_key.note_epoch("gw-1", 4) == 5
    assert device_key.note_epoch("unknown", 1) is None


def test_enroll_refuses_the_gateways_own_machine(_key_home: Path) -> None:
    result = runner.invoke(
        app, ["enroll", "--code", "ABCD-EFGH", "--gateway-url", "ws://127.0.0.1:18789/ws"]
    )
    assert result.exit_code == 1
    assert "needs no pairing" in result.output
    assert not _key_home.exists()  # no key is made for a refusal


@pytest.mark.parametrize("command", [["pair"], ["revoke", "abc"], ["revoke-sessions"], ["reset"]])
def test_changing_who_is_paired_is_for_the_gateways_own_terminal(command: list[str]) -> None:
    result = runner.invoke(app, [*command, "--gateway-url", "wss://box.example/ws"])
    assert result.exit_code == 1
    assert "machine that runs the gateway" in result.output


def test_a_paired_machine_may_ask_to_pair_or_revoke_but_never_reset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    device_key.ensure_key()
    device_key.remember_gateway("gw-1", url="wss://box.example/ws", epoch=0)
    sent: list[tuple[str, dict[str, Any]]] = []

    def call(method: str, params: dict[str, Any], **_kwargs: Any) -> dict[str, Any]:
        sent.append((method, params))
        return {"code": "ABCDEFGH", "expiresInMs": 120_000, "revoked": "abc"}

    monkeypatch.setattr("agentos.cli.devices_cmd._call", call)
    monkeypatch.setattr(
        "agentos.cli.wallet_cmd.read_password",
        lambda *_a, **_k: pytest.fail("a paired machine is not asked the vault password"),
    )
    remote = ["--gateway-url", "wss://box.example/ws"]
    assert "ABCD-EFGH" in runner.invoke(app, ["pair", "--label", "phone", *remote]).output
    assert runner.invoke(app, ["revoke", "abc", *remote]).exit_code == 0
    assert sent == [
        ("devices.pair.mint", {"label": "phone"}),
        ("devices.revoke", {"deviceId": "abc"}),
    ]
    reset = runner.invoke(app, ["reset", *remote])
    assert reset.exit_code == 1 and "machine that runs the gateway" in reset.output


def test_nothing_is_done_from_an_agents_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("agentos.cli.gateway_client.agent_session_marker", lambda: "agent:main")
    for command in (["pair"], ["revoke", "abc"], ["revoke-sessions"], ["enroll", "--code", "x"]):
        result = runner.invoke(app, [*command, "--gateway-url", "ws://127.0.0.1:18789/ws"])
        assert result.exit_code == 1
        assert "agent's session" in result.output


def test_revoke_sessions_keeps_pairing_and_accepts_zero(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def call(method: str, params: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        calls.append((method, params))
        return {"deviceId": "abc", "ended": 0}

    monkeypatch.setattr("agentos.cli.devices_cmd._call", call)
    local = ["--gateway-url", "ws://127.0.0.1:18789/ws"]
    assert runner.invoke(app, ["revoke-sessions", *local]).exit_code == 1
    assert not calls
    result = runner.invoke(app, ["revoke-sessions", "abc", *local])
    assert result.exit_code == 0, result.output
    assert "Ended 0" in result.output and "abc stays paired" in result.output
    device_key.ensure_key()
    remote = "wss://box.example/ws"
    device_key.remember_gateway("gw-1", url=remote, epoch=0)
    result = runner.invoke(app, ["revoke-sessions", "--json", "--gateway-url", remote])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output) == {"deviceId": "abc", "ended": 0}
    assert calls == [
        ("devices.session.revoke", {"deviceId": "abc"}),
        ("devices.session.revoke", {}),
    ]
    assert device_key.paired_host("gw-1") == "box.example"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@contextlib.asynccontextmanager
async def _gateway() -> AsyncIterator[str]:
    port = _free_port()
    config = GatewayConfig(
        auth=AuthConfig(mode="token", token=_TOKEN, devices=DevicesConfig(mode="required"))
    )
    server = uvicorn.Server(
        uvicorn.Config(
            create_gateway_app(config),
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
        yield f"ws://127.0.0.1:{port}/ws"
    finally:
        server.should_exit = True
        await asyncio.wait_for(task, timeout=10)


@pytest.fixture
def registry(tmp_path: Path) -> Any:
    registry = get_device_registry()
    registry.reset()
    registry.configure(
        path=tmp_path / "gw" / "wallets" / "devices.json", seal_key=lambda: b"s" * 32
    )
    get_agent_surface().reset()
    get_pairing_codes().reset()
    yield registry
    registry.reset()
    get_agent_surface().reset()
    get_pairing_codes().reset()


async def test_the_client_signs_the_challenge_and_takes_a_session(
    registry: DeviceRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("agentos.cli.gateway_client.read_operator_secret", lambda: None)
    key = device_key.ensure_key()
    public = base64.b64decode(device_key.public_key_b64(key))
    async with _gateway() as url:
        # Not paired yet: the client presents the token alone.
        client = GatewayClient(auto_reconnect=False)
        await client.connect(url, token=_TOKEN)
        try:
            assert client.operator_proved is False
            assert await client.device_session_headers() == {}
        finally:
            await client.close()

        device = registry.add(label="laptop", pubkey=public)
        device_key.remember_gateway(registry.gateway_id(), url=url, epoch=0)
        client = GatewayClient(auto_reconnect=False)
        await client.connect(url, token=_TOKEN)
        try:
            assert client.operator_proved is True
            assert client.devices == {
                "mode": "required",
                "epoch": 0,
                "enroll": False,
                "via": "device",
                "deviceId": device.device_id,
            }
            headers = await client.device_session_headers()
            session = headers["x-agentos-device-session"]
            found = registry.resolve_session(session)
            assert found is not None and found[0].device_id == device.device_id
            assert await client.device_session_headers() == headers  # kept, not minted again
        finally:
            await client.close()
        token = device_key.paired_gateways()[registry.gateway_id()]["device_token"]
        assert token.startswith("dt1_") and token != _TOKEN
        client = GatewayClient(auto_reconnect=False)
        await client.connect(url, token=None)
        try:
            assert client.operator_proved and await client.device_session_headers()
        finally:
            await client.close()


async def test_the_client_signs_a_request_the_gateway_asks_a_signature_for(
    registry: DeviceRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``devices.pair.mint`` from a paired machine is sent signed, once."""
    from types import SimpleNamespace

    from agentos.gateway import signed_requests

    monkeypatch.setattr("agentos.cli.gateway_client.read_operator_secret", lambda: None)
    monkeypatch.setattr(
        "agentos.gateway.rpc_devices._vault",
        lambda: SimpleNamespace(ledger_seal_key=lambda: b"s" * 32),
    )
    recorded: list[Any] = []
    monkeypatch.setattr(signed_requests, "record_signed_request", recorded.append)
    signed_requests.get_challenge_store().reset()
    key = device_key.ensure_key()
    device = registry.add(label="laptop", pubkey=base64.b64decode(device_key.public_key_b64(key)))
    async with _gateway() as url:
        device_key.remember_gateway(registry.gateway_id(), url=url, epoch=0)
        client = GatewayClient(auto_reconnect=False)
        await client.connect(url, token=_TOKEN)
        try:
            sent: list[tuple[str, Any]] = []
            once = client._call_once

            async def spy(method: str, params: dict | None = None) -> Any:
                sent.append((method, params))
                return await once(method, params)

            monkeypatch.setattr(client, "_call_once", spy)
            # A password would never be part of what is signed.
            password = "test!secret!marker"
            minted = await client.call(
                "devices.pair.mint", {"label": "phone", "password": password}
            )
            assert len(minted["code"]) == 8
            # Signed the first time: the password never went out in a request
            # the gateway was going to refuse.
            assert [method for method, _ in sent] == ["devices.challenge", "devices.pair.mint"]
            assert set(sent[1][1] or {}) == {"signed"}
            assert sent[1][1]["signed"]["secrets"] == {"password": password}
            (signed,) = recorded
            assert signed.device_id == device.device_id and signed.method == "devices.pair.mint"
            assert signed.signed_params == {"label": "phone"}
            assert password not in signed.statement
            # The statement commits to the password under a fresh salt sent beside it.
            salt = base64.urlsafe_b64decode(sent[1][1]["signed"]["secretsSalt"] + "=")
            assert len(salt) == signed_requests.SECRETS_SALT_BYTES
            assert json.loads(signed.statement)["secretsHash"] == signed_requests.secrets_hash(
                salt, {"password": password}
            )
            # A method that needs no signature goes out as it always did.
            assert (await client.call("devices.list"))["devices"][0]["current"] is True
            assert len(recorded) == 1
        finally:
            await client.close()


@pytest.mark.parametrize(("version", "update"), [(None, "the gateway"), (3, "the agentos CLI")])
async def test_the_client_signs_nothing_for_a_gateway_of_another_statement_form(
    monkeypatch: pytest.MonkeyPatch, version: int | None, update: str
) -> None:
    """A gateway older (or newer) than the CLI is named before anything is signed or sent."""
    challenge: dict[str, Any] = {"gatewayId": "gw", "deviceId": "d", "nonce": "n", "expiresAt": 1}
    if version is not None:
        challenge["statementVersion"] = version
    sent: list[str] = []

    async def once(method: str, params: dict | None = None) -> Any:
        sent.append(method)
        return challenge

    def never(*_: Any) -> str:
        raise AssertionError("signed")

    monkeypatch.setattr(device_key, "request_proof", never)
    client = GatewayClient(auto_reconnect=False)
    monkeypatch.setattr(client, "_call_once", once)
    with pytest.raises(GatewayRPCError) as caught:
        await client._call_signed("wallet.unlock", {"password": "pw"})
    assert caught.value.code == "device.statement_version"
    assert f"Update {update}" in str(caught.value) and "pw" not in str(caught.value)
    assert sent == ["devices.challenge"]


_REMOTE = {"x-forwarded-for": "100.101.102.103"}


async def test_an_unpaired_machine_is_told_how_to_pair(
    registry: DeviceRegistry, monkeypatch: pytest.MonkeyPatch
) -> None:
    """From another machine the token alone only pairs: say so, not METHOD_NOT_FOUND."""
    import websockets

    from agentos.cli import gateway_client
    from agentos.cli.gateway_client import GatewayRPCError

    monkeypatch.setattr("agentos.cli.gateway_client.read_operator_secret", lambda: None)
    monkeypatch.setattr(
        gateway_client,
        "open_websocket",
        lambda url: websockets.connect(url, additional_headers=_REMOTE),
    )
    key = device_key.ensure_key()

    async def refusal(url: str) -> str:
        client = GatewayClient(auto_reconnect=False)
        await client.connect(url, token=_TOKEN)
        try:
            assert client.devices.get("enroll") is True
            pending = await client.call(
                "devices.pair.request", {"pubkey": device_key.public_key_b64(key)}
            )
            assert pending["deviceId"] == device_key.device_id(key)
            assert pending["requestId"]
            with pytest.raises(GatewayRPCError) as refused:
                await client._call("sessions.list")
            assert refused.value.code == "DEVICE_NOT_PAIRED"
            return str(refused.value)
        finally:
            await client.close()

    async with _gateway() as url:
        message = await refusal(url)
        assert "is not paired" in message and "agentos devices enroll" in message

        # Paired at another address: the key is not used here, and that is the reason given.
        device_key.remember_gateway(registry.gateway_id(), url="wss://box.example/ws", epoch=0)
        message = await refusal(url)
        assert "paired with this gateway at box.example" in message

        # Paired here once, and revoked since: the signature is refused.
        device_key.remember_gateway(registry.gateway_id(), url=url, epoch=0)
        message = await refusal(url)
        assert "revoked" in message
        assert key is not None


def test_reset_needs_the_gateway_stopped_and_the_vault_password(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agentos.gateway import devices as gateway_devices

    path = tmp_path / "gw" / "wallets" / "devices.json"
    path.parent.mkdir(parents=True)
    path.write_text("{}")
    monkeypatch.setattr(gateway_devices, "default_devices_path", lambda state_dir=None: path)

    class _Vault:
        initialized = True

        def verify_password(self, password: str) -> None:
            if password != "hunter2":
                raise ValueError("wrong")

    monkeypatch.setattr("agentos.trading.vault.Vault", _Vault)
    local = ["reset", "--gateway-url", "ws://127.0.0.1:1/ws"]

    monkeypatch.setattr("agentos.cli.console_cmd._gateway_listening", lambda *_a, **_k: True)
    running = runner.invoke(app, local)
    assert running.exit_code == 1 and "Stop the gateway first" in running.output
    assert path.exists()

    monkeypatch.setattr("agentos.cli.console_cmd._gateway_listening", lambda *_a, **_k: False)
    monkeypatch.setenv("AGENTOS_WALLET_PASSWORD", "nope")
    wrong = runner.invoke(app, local)
    assert wrong.exit_code == 1 and "Wrong vault password" in wrong.output
    assert path.exists()

    monkeypatch.setenv("AGENTOS_WALLET_PASSWORD", "hunter2")
    done = runner.invoke(app, local)
    assert done.exit_code == 0, done.output
    assert not path.exists()
    assert "No paired devices" in runner.invoke(app, local).output


def test_cli_requests_and_decides_on_the_host(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def call(method: str, params: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        calls.append((method, params))
        entry = {
            "deviceId": device_key.device_id(device_key.ensure_key()),
            "requestId": "req",
            "label": "phone",
        }
        return {
            "devices.pair.request": entry,
            "devices.pair.list": {"requests": [entry]},
            "devices.pair.approve": {"code": "ABCDEFGH", "expiresInMs": 120000},
            "devices.pair.reject": {"rejected": "req"},
        }[method]

    monkeypatch.setattr("agentos.cli.devices_cmd._call", call)
    monkeypatch.setattr("agentos.cli.wallet_cmd.read_password", lambda *a, **kw: "password")
    remote = ["--gateway-url", "wss://box.example/ws"]
    here = ["--gateway-url", "ws://127.0.0.1:18791/ws"]
    assert runner.invoke(app, ["request", *here]).exit_code == 1
    assert runner.invoke(app, ["approve", "req", *remote]).exit_code == 1
    assert not calls
    result = runner.invoke(app, ["request", "--label", "phone", *remote, "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["requestId"] == "req"
    assert calls[-1] == (
        "devices.pair.request",
        {"pubkey": device_key.public_key_b64(device_key.ensure_key()), "label": "phone"},
    )
    assert not device_key.paired_gateways()
    assert "phone" in runner.invoke(app, ["pending", *here]).output
    assert "ABCD-EFGH" in runner.invoke(app, ["approve", "req", *here]).output
    assert calls[-1] == ("devices.pair.approve", {"requestId": "req", "password": "password"})
    assert "Rejected req" in runner.invoke(app, ["reject", "req", *here]).output


async def test_gateway_rotation_recovers_stored_token_once(registry, monkeypatch):
    monkeypatch.setattr("agentos.cli.gateway_client.read_operator_secret", lambda: None)
    key = device_key.ensure_key()
    device = registry.add(label="laptop", pubkey=base64.b64decode(device_key.public_key_b64(key)))
    gateway = registry.gateway_id()
    old = device.token("previous-gateway-secret", gateway)
    async with _gateway() as url:
        device_key.remember_gateway(gateway, url=url, epoch=0, token=old)
        client = GatewayClient(auto_reconnect=False)
        try:
            await client.connect(url, token=_TOKEN)
            assert client.operator_proved
            assert device_key.paired_gateways()[gateway]["device_token"] == device.token(
                _TOKEN, gateway
            )
        finally:
            await client.close()
        registry.change_token(device.device_id, revoke=True)
        client = GatewayClient(auto_reconnect=False)
        try:
            await client.connect(url, token=_TOKEN)
            assert not client.operator_proved
        finally:
            await client.close()


def test_device_token_pins_the_normalized_endpoint():
    device_key.ensure_key()
    token = "dt1_" + "a" * 64
    device_key.remember_gateway("gateway", url="wss://box.example/ws", epoch=0, token=token)
    proof = device_key.connect_proof("gateway", "n", url="wss://BOX.example:443/ws")
    assert proof and proof["device_token"] == token
    for url in ("ws://box.example/ws", "wss://box.example:444/ws", "wss://box.example/other"):
        assert device_key.connect_proof("gateway", "n", url=url) is None
        assert device_key.connect_proof("gateway", "n", url=url, gateway_retry=True) is None
