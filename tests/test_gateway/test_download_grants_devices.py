"""A download grant minted for a paired device ends with that device's standing."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import AgentBinding
from agentos.gateway.auth import AccessContext
from agentos.gateway.config import AttachmentsConfig, AuthConfig, GatewayConfig
from agentos.gateway.download_grants import (
    get_download_grants,
    pairing_for_grant,
    register_download_routes,
)
from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.gateway.websocket import end_device_sessions, revoke_device
from agentos.gateway.websocket import get_registry as get_connections
from tests.test_gateway.test_devices import _registry, paired  # noqa: F401
from tests.test_gateway.test_devices_tamper import (  # noqa: F401
    _device_conn,
    _forge,
    _reboot_locked,
    connections,
)
from tests.test_gateway.test_download_grants import (
    SESSION_KEY,
    _FakeSessionManager,
    _publish,
    write_transcript_material,
)

KINDS = ["artifact", "attachment", "workspace"]
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


@pytest.fixture(autouse=True)
def _clean_grants() -> Any:
    get_download_grants().clear()
    yield
    get_download_grants().clear()


@pytest.fixture
def config(tmp_path: Path) -> GatewayConfig:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "pic.png").write_bytes(PNG)
    return GatewayConfig(
        auth=AuthConfig(mode="token", token="secret"),
        attachments=AttachmentsConfig(media_root=str(tmp_path / "media")),
        workspace_dir=str(workspace),
    )


def _device(device_id: str | None, via: str | None = "device", **fields: Any) -> AccessContext:
    return AccessContext(
        surface=ConnectionSurface.CONTROL,
        admitted=True,
        credential_verified=True,
        operator_via=via,
        device_id=device_id,
        **fields,
    )


async def _mint(
    config: GatewayConfig, kind: str, access: AccessContext, conn_id: str = "conn-1"
) -> Any:
    media = Path(str(config.attachments.media_root))
    if kind == "workspace":
        method, params = "workspace.files.download", {"path": "pic.png"}
    elif kind == "artifact":
        method = "artifacts.download"
        params = {"session_key": SESSION_KEY, "artifact_id": _publish(media).id}
    else:
        sha, _, _ = write_transcript_material(
            media_root=media, session_id="session-1", payload=b"attached"
        )
        method = "artifacts.download"
        params = {"session_key": SESSION_KEY, "attachment_sha256": sha}
    ctx = RpcContext(
        conn_id=conn_id, access=access, config=config, session_manager=_FakeSessionManager()
    )
    return await get_dispatcher().dispatch("r", method, params, ctx)


async def _url(config: GatewayConfig, kind: str, access: AccessContext, conn_id: str = "conn-1"):  # noqa: ANN202
    res = await _mint(config, kind, access, conn_id)
    assert res.ok, res.error
    return str(res.payload["url"])


def _client(config: GatewayConfig, *, connection_alive: Any = lambda _conn_id: True) -> TestClient:
    """The route; by default every socket still counts as open, so only the device decides."""
    app = Starlette()
    register_download_routes(
        app,
        config=config,
        session_manager=_FakeSessionManager(),
        connection_alive=connection_alive,
    )
    return TestClient(app)


@pytest.mark.parametrize("via", ["device", "device_session"])
@pytest.mark.parametrize("kind", KINDS)
async def test_a_revoked_devices_grant_is_refused(
    paired: Any,  # noqa: F811
    config: GatewayConfig,
    kind: str,
    via: str,
) -> None:
    registry, _key, device, _vault = paired
    url = await _url(config, kind, _device(device.device_id, via))
    client = _client(config)
    assert client.get(url).status_code == 200
    assert registry.revoke(device.device_id) == "revoked"
    refused = client.get(url)
    assert refused.status_code == 404
    # Nothing tells the caller which reason it hit.
    assert refused.json() == {"error": "Download not found", "code": "NOT_FOUND"}
    assert client.head(url).status_code == 404
    assert client.get(url + "?variant=thumbnail").status_code == 404


@pytest.mark.parametrize("kind", KINDS)
async def test_a_grant_is_refused_once_the_registry_fails_its_check(
    paired: Any,  # noqa: F811
    config: GatewayConfig,
    tmp_path: Path,
    kind: str,
) -> None:
    registry, _key, device, _vault = paired
    path = tmp_path / "wallets" / "devices.json"
    _forge(path)
    vault = _reboot_locked(registry, path)
    url = await _url(config, kind, _device(device.device_id))
    client = _client(config)
    assert client.get(url).status_code == 200
    # The request for the file is what finds the broken seal: nothing settled it before.
    vault.unlocked = True
    assert client.get(url).status_code == 404
    assert registry.state() == "tampered"


async def test_a_provisional_devices_grant_outlives_a_seal_that_checks_out(
    paired: Any,  # noqa: F811
    config: GatewayConfig,
    tmp_path: Path,
) -> None:
    registry, _key, device, _vault = paired
    vault = _reboot_locked(registry, tmp_path / "wallets" / "devices.json")
    url = await _url(config, "artifact", _device(device.device_id))
    vault.unlocked = True
    assert _client(config).get(url).status_code == 200
    assert registry.state() == "verified"


async def test_a_new_pairing_of_the_same_key_does_not_revive_the_grant(
    paired: Any,  # noqa: F811
    config: GatewayConfig,
    tmp_path: Path,
) -> None:
    registry, key, device, _vault = paired
    url = await _url(config, "artifact", _device(device.device_id))
    # The device list started over (``agentos devices reset``), and the machine came back.
    clock = device.created_at + 1
    again = _registry(tmp_path / "again", clock_ms=lambda: clock)
    assert again.add(label="laptop", pubkey=key.public).device_id == device.device_id
    registry.reset()
    registry.configure(path=tmp_path / "again" / "wallets" / "devices.json", seal_key=_vault)
    assert registry.standing(device.device_id) == "verified"
    client = _client(config)
    assert client.get(url).status_code == 404
    fresh = await _url(config, "artifact", _device(device.device_id))
    assert client.get(fresh).status_code == 200


async def test_a_rotated_credential_ends_the_grant(
    paired: Any,  # noqa: F811
    config: GatewayConfig,
) -> None:
    registry, _key, device, _vault = paired
    url = await _url(config, "artifact", _device(device.device_id))
    registry.change_token(device.device_id, revoke=False)
    assert _client(config).get(url).status_code == 404


async def test_a_standing_that_cannot_be_read_refuses(
    paired: Any,  # noqa: F811
    config: GatewayConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry, _key, device, _vault = paired
    url = await _url(config, "artifact", _device(device.device_id))

    def broken() -> str:
        raise OSError("unreadable")

    monkeypatch.setattr(registry, "state", broken)
    assert _client(config).get(url).status_code == 404


async def test_a_device_revoked_while_the_file_is_looked_up_gets_no_grant(
    paired: Any,  # noqa: F811
    config: GatewayConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry, _key, device, _vault = paired

    async def revoke_meanwhile(_self: Any, _session_key: str) -> object:
        registry.revoke(device.device_id)
        return type("Row", (), {"session_id": "session-1"})()

    monkeypatch.setattr(_FakeSessionManager, "get_session", revoke_meanwhile)
    res = await _mint(config, "artifact", _device(device.device_id))
    assert res.error is not None and res.error.code == "device.revoked"
    assert get_download_grants().live_count() == 0


@pytest.mark.parametrize("kind", KINDS)
async def test_a_grant_with_no_device_behind_it_is_unaffected(
    paired: Any,  # noqa: F811
    config: GatewayConfig,
    tmp_path: Path,
    kind: str,
) -> None:
    registry, _key, device, _vault = paired
    console = await _url(config, kind, _device(None, None))
    # The desktop app's own proof keeps its connection open; its grants stay too.
    desktop = await _url(config, kind, _device(device.device_id, "desktop"))
    registry.revoke(device.device_id)
    client = _client(config)
    assert client.get(console).status_code == 200
    assert client.get(desktop).status_code == 200


def test_an_agent_binding_outranks_the_device_it_also_named(paired: Any) -> None:  # noqa: F811
    """``settle_devices`` leaves such a connection open, so its grants follow it."""
    registry, _key, device, _vault = paired
    access = replace(_device(device.device_id), agent=AgentBinding(via="token"))
    registry.revoke(device.device_id)
    assert pairing_for_grant(RpcContext(conn_id="conn-1", access=access)) is None


@pytest.mark.parametrize("end", ["revoke", "end_sessions"])
async def test_a_connection_cut_off_serves_nothing_while_its_peer_delays_the_close(
    paired: Any,  # noqa: F811
    connections: Any,  # noqa: F811
    config: GatewayConfig,
    end: str,
) -> None:
    """Ended sessions leave the device paired, so the connection itself has to say no."""
    _registry_, _key, device, _vault = paired
    conn = connections(_device_conn("silent", device.device_id, "device_session", silent=True))
    conn.access = replace(conn.access, device_session="digest")
    url = await _url(config, "artifact", conn.access, "silent")
    client = _client(config, connection_alive=None)
    assert client.get(url).status_code == 200
    if end == "revoke":
        await revoke_device(device.device_id)
    else:
        end_device_sessions(device.device_id)
    assert get_connections().get("silent") is conn
    assert client.get(url).status_code == 404
