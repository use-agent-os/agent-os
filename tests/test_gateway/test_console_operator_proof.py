"""The web console proves the operator with the operator file, on its WebSocket only.

The loopback console is ``unbound`` and cannot decide a setup proposal. It can
present ``auth.operatorSecret`` (the secret in ``<state>/wallets/operator.secret``,
which the operator pastes into the console or carries in a link fragment) in its
``connect``. This pins who that makes the operator and who it does not:

* the WebSocket with the secret is the operator and may decide;
* without it, with a stale secret, or during an exec window, it is refused;
* the same secret in an HTTP header is ignored, and no HTTP response holds it.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.testclient import TestClient

from agentos.agents.registry import AgentRegistry
from agentos.gateway import setup_proposals as sp
from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import AgentSurface, get_agent_surface, operator_standing
from agentos.gateway.app import create_gateway_app
from agentos.gateway.auth import AccessContext
from agentos.gateway.config import GatewayConfig
from agentos.gateway.config_persist import persist_config, set_runtime_overrides
from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.session.storage import SessionStorage

PROPOSER = {"agent_id": "main", "session_key": "agent:main:chat-1", "caller_kind": "agent"}
_HEADERS = {"host": "127.0.0.1:18791"}


@pytest.fixture(autouse=True)
def _clean() -> Any:
    set_runtime_overrides({})
    get_agent_surface().reset()
    yield
    get_agent_surface().reset()
    set_runtime_overrides({})


@pytest.fixture
def secret(tmp_path: Path) -> str:
    path = get_agent_surface().ensure_operator_file(tmp_path / "home")
    return path.read_text(encoding="utf-8").strip()


def _access(auth: dict[str, Any], *, file_secret: bool = True) -> AccessContext:
    base = AccessContext(
        surface=ConnectionSurface.CONTROL, admitted=True, credential_verified=False, agent=None
    )
    return get_agent_surface().attach(base, auth, file_secret=file_secret)


@pytest.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "agentos.gateway.config_persist.persist_config", lambda config, explicit_paths=None: None
    )
    storage = await SessionStorage.open(str(tmp_path / "sessions.db"))
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg)
    service = sp.SetupProposalService(
        storage=storage, registry=registry, workspace_root=tmp_path / "workspaces"
    )
    sp.set_setup_service(service)
    view = await service.propose(
        summary="Add a research agent",
        changes=[{"op": "agent.create", "agent_id": "research"}],
        **PROPOSER,
    )
    yield SimpleNamespace(cfg=cfg, registry=registry, service=service, view=view)
    sp.set_setup_service(None)
    await storage.close()


async def _approve(env: SimpleNamespace, access: AccessContext):
    ctx = RpcContext(conn_id="c", access=access, config=env.cfg, agent_registry=env.registry)
    params = {"id": env.view["id"], "contentHash": env.view["contentHash"]}
    return await get_dispatcher().dispatch("r", "setup.proposals.approve", params, ctx)


# ── who the secret makes the operator ────────────────────────────────────────


async def test_the_console_websocket_with_the_operator_secret_can_approve(
    env: SimpleNamespace, secret: str
) -> None:
    access = _access({"operatorSecret": secret})

    assert access.agent is None
    res = await _approve(env, access)

    assert res.ok, res.error
    assert res.payload["proposal"]["status"] == "applied"
    assert [a.id for a in env.cfg.agents] == ["research"]


async def test_the_console_without_the_secret_is_refused(env: SimpleNamespace, secret: str) -> None:
    access = _access({})

    res = await _approve(env, access)

    assert access.agent is not None and access.agent.via == "unbound"
    assert res.error.code == "setup.operator_required"
    assert env.cfg.agents == []


async def test_a_stale_or_wrong_secret_is_refused(env: SimpleNamespace, secret: str) -> None:
    for wrong in ("not-the-secret", secret + "x", secret[:-1]):
        res = await _approve(env, _access({"operatorSecret": wrong}))
        assert res.error.code == "setup.operator_required"
    assert env.cfg.agents == []


async def test_the_secret_during_an_exec_window_is_refused(
    env: SimpleNamespace, secret: str
) -> None:
    surface = get_agent_surface()
    with surface.exec_window("agent:main:chat-1"):
        access = _access({"operatorSecret": secret})
        res = await _approve(env, access)
    assert access.agent is not None and access.agent.via == "window"
    assert res.error.code == "setup.operator_required"
    assert res.error.details["via"] == "window"
    assert env.cfg.agents == []
    # Once the window closes the same secret works again.
    assert _access({"operatorSecret": secret}).agent is None


async def test_the_secret_next_to_an_agent_token_is_the_agents(
    env: SimpleNamespace, secret: str
) -> None:
    token = get_agent_surface().mint_token("agent:main:chat-1", "main")
    res = await _approve(env, _access({"agentToken": token, "operatorSecret": secret}))
    assert res.error.code == "setup.operator_required"


async def test_the_secret_in_an_http_header_is_ignored(env: SimpleNamespace, secret: str) -> None:
    # What ``app._make_ctx`` does for a request: the header's secret binds with
    # ``file_secret=False``, the way HTTP never honours the operator file.
    access = _access({"operatorSecret": secret}, file_secret=False)
    assert access.agent is not None and access.agent.via == "unbound"
    res = await _approve(env, access)
    assert res.error.code == "setup.operator_required"


async def test_the_desktop_spawn_secret_still_decides(env: SimpleNamespace) -> None:
    surface = AgentSurface()
    surface.set_operator_secret("desktop-spawn-secret")
    access = surface.attach(
        AccessContext(surface=ConnectionSurface.CONTROL, admitted=True, credential_verified=False),
        {"operatorSecret": "desktop-spawn-secret"},
    )
    assert access.agent is None
    res = await _approve(env, access)
    assert res.ok, res.error


# ── what the console is told about itself ────────────────────────────────────


def test_the_hello_standing_says_why_without_carrying_a_secret(secret: str) -> None:
    proved = _access({"operatorSecret": secret})
    assert operator_standing(proved, {"operatorSecret": secret}) == {
        "proved": True,
        "via": None,
        "presented": True,
    }
    anonymous = _access({})
    assert operator_standing(anonymous, {}) == {
        "proved": False,
        "via": "unbound",
        "presented": False,
    }
    stale = _access({"operatorSecret": "old"})
    assert operator_standing(stale, {"operatorSecret": "old"})["presented"] is True
    with get_agent_surface().exec_window("agent:main:x"):
        window = _access({"operatorSecret": secret})
    assert operator_standing(window, {"operatorSecret": secret})["via"] == "window"
    assert secret not in str(operator_standing(proved, {"operatorSecret": secret}))


def _hello(config: GatewayConfig, auth: dict[str, str]) -> dict[str, Any]:
    client = TestClient(create_gateway_app(config), client=("127.0.0.1", 50000))
    with client.websocket_connect("/ws", headers=_HEADERS) as ws:
        ws.receive_json()
        params = {"minProtocol": 3, "maxProtocol": 3, "auth": auth}
        ws.send_json({"type": "req", "id": "c", "method": "connect", "params": params})
        hello = ws.receive_json()
        assert hello["type"] == "hello-ok"
        ws.send_json(
            {
                "type": "req",
                "id": "a",
                "method": "setup.proposals.approve",
                "params": {"id": "x", "contentHash": "y"},
            }
        )
        while True:
            frame = ws.receive_json()
            if frame.get("type") == "res" and frame.get("id") == "a":
                return {"hello": hello, "approve": frame}


@pytest.fixture
def config(tmp_path: Path) -> GatewayConfig:
    cfg = GatewayConfig(state_dir=str(tmp_path / "state"))
    cfg.config_path = str(tmp_path / "cfg.toml")
    persist_config(cfg)
    return cfg


def test_over_the_real_socket_the_secret_proves_the_console(
    config: GatewayConfig, secret: str
) -> None:
    with_secret = _hello(config, {"operatorSecret": secret})
    without = _hello(config, {})

    assert with_secret["hello"]["auth"]["operator"] == {
        "proved": True,
        "via": None,
        "presented": True,
    }
    # Past the operator check the call reaches the service (none installed here).
    assert with_secret["approve"]["error"]["code"] != "setup.operator_required"
    assert without["hello"]["auth"]["operator"]["proved"] is False
    assert without["approve"]["error"]["code"] == "setup.operator_required"
    assert secret not in str(without)


def test_nothing_the_gateway_serves_over_http_holds_the_secret(
    config: GatewayConfig, secret: str
) -> None:
    client = TestClient(create_gateway_app(config), client=("127.0.0.1", 50000))
    headers = {**_HEADERS, "x-agentos-operator-secret": secret}
    for path in ("/api/config", "/api/approvals", "/api/agents", "/api/system/status", "/control/"):
        res = client.get(path, headers=headers)
        assert secret not in res.text, path
        assert secret not in str(dict(res.headers)), path
    res = client.get("/control/api/bootstrap", headers=headers)
    assert secret not in res.text
    rpc = client.post(
        "/api/v1/rpc",
        headers=headers,
        json={"method": "setup.proposals.approve", "params": {"id": "x", "contentHash": "y"}},
    )
    assert secret not in rpc.text
    assert not (rpc.status_code == 200 and rpc.json().get("ok") is True)


def test_the_state_directory_is_the_only_place_the_secret_is_served_from(
    secret: str, tmp_path: Path
) -> None:
    path = get_agent_surface().operator_file
    assert path is not None and path.read_text(encoding="utf-8").strip() == secret
    if sys.platform != "win32":  # POSIX modes do not apply on Windows
        assert oct(path.stat().st_mode & 0o777) == "0o600"
