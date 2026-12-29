"""Who may ask on GitHub, and with which account, is the owner's to set.

``config.set``, ``config.patch`` and ``config.apply`` over the real ``/ws``
handshake, and the commit every writer goes through.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from starlette.testclient import TestClient

from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import AgentBinding, get_agent_surface
from agentos.gateway.app import create_gateway_app
from agentos.gateway.auth import AccessContext
from agentos.gateway.config import GatewayConfig
from agentos.gateway.config_commit import commit_config
from agentos.gateway.config_persist import persist_config, set_runtime_overrides

STRANGER = {"id": 666, "login": "mallory"}


@pytest.fixture(autouse=True)
def _clean() -> Any:
    set_runtime_overrides({})
    get_agent_surface().reset()
    yield
    get_agent_surface().reset()
    set_runtime_overrides({})


@pytest.fixture
def config(tmp_path: Path) -> GatewayConfig:
    config = GatewayConfig(
        state_dir=str(tmp_path / "state"),
        work={"agent_id": "helper", "github": {"repo": "acme/site", "allowed_users": [{"id": 1}]}},
    )
    config.config_path = str(tmp_path / "cfg.toml")
    persist_config(config)
    return config


class _Client:
    def __init__(self, ws: Any, auth: dict[str, str]) -> None:
        self._ws = ws
        ws.receive_json()  # challenge
        self._ws.send_json(
            {
                "type": "req",
                "id": "c",
                "method": "connect",
                "params": {"minProtocol": 3, "maxProtocol": 3, "auth": auth},
            }
        )
        assert ws.receive_json()["type"] == "hello-ok"

    def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self._ws.send_json({"type": "req", "id": method, "method": method, "params": params})
        while True:
            frame = self._ws.receive_json()
            if frame.get("type") == "res" and frame.get("id") == method:
                return frame


def _widened(config: GatewayConfig) -> dict[str, Any]:
    payload = config.model_dump(mode="json")
    payload["work"]["enabled"] = True
    payload["work"]["github"]["allowed_users"].append(STRANGER)
    return payload


def _open(config: GatewayConfig) -> Any:
    client = TestClient(create_gateway_app(config), client=("127.0.0.1", 50000))
    return client.websocket_connect("/ws", headers={"host": "127.0.0.1:18791"})


@pytest.mark.parametrize("binding", ["unbound", "token"])
def test_no_config_method_lets_anyone_but_the_owner_change_it(
    config: GatewayConfig, binding: str
) -> None:
    path = Path(str(config.config_path))
    before = path.read_bytes()
    auth = {}
    if binding == "token":
        auth = {"agentToken": get_agent_surface().mint_token("agent:helper:main", "helper")}
    with _open(config) as ws:
        client = _Client(ws, auth)
        answers = [
            client.call("config.set", {"path": "work.enabled", "value": True}),
            client.call("config.set", {"path": "work.agent_id", "value": "main"}),
            client.call("config.patch", {"patches": {"work.github.allowed_users": [STRANGER]}}),
            client.call("config.patch", {"patches": {"work": {"enabled": True}}}),
            client.call("config.apply", {"config": _widened(config)}),
        ]
    assert [answer["ok"] for answer in answers] == [False] * 5, answers
    assert (config.work.enabled, config.work.agent_id) == (False, "helper")
    assert [user.id for user in config.work.github.allowed_users] == [1]
    assert path.read_bytes() == before


@pytest.mark.parametrize("binding", ["unbound", "token"])
def test_who_may_ask_for_a_change_and_what_checks_it_is_the_owners_too(
    config: GatewayConfig, binding: str
) -> None:
    before = Path(str(config.config_path)).read_bytes()
    auth = {}
    if binding == "token":
        auth = {"agentToken": get_agent_surface().mint_token("agent:helper:main", "helper")}
    with _open(config) as ws:
        client = _Client(ws, auth)
        answers = [
            client.call("config.set", {"path": f"work.change.{key}", "value": value})
            for key, value in (
                ("enabled", True),
                ("allowed_users", [STRANGER]),
                ("check_command", ["sh", "-c", "true"]),
                ("check_read_paths", ["/"]),
            )
        ]
    assert [answer["ok"] for answer in answers] == [False] * 4, answers
    assert config.work.change == type(config.work.change)()
    assert Path(str(config.config_path)).read_bytes() == before


def test_the_owner_changes_it(config: GatewayConfig) -> None:
    get_agent_surface().set_operator_secret("desktop-secret")
    with _open(config) as ws:
        client = _Client(ws, {"operatorSecret": "desktop-secret"})
        answer = client.call("config.patch", {"patches": {"work.github.poll_seconds": 90}})
    assert answer["ok"], answer
    assert answer["payload"]["restartRequired"] is True
    on_disk = tomllib.loads(Path(str(config.config_path)).read_text())
    assert on_disk["work"]["github"]["poll_seconds"] == 90


@pytest.mark.parametrize("via", ["token", "process", "window", "unbound"])
def test_a_writer_that_reports_no_change_is_still_refused(config: GatewayConfig, via: str) -> None:
    access = AccessContext(
        surface=ConnectionSurface.CONTROL,
        admitted=True,
        credential_verified=False,
        agent=AgentBinding(via=via),
    )
    ctx = SimpleNamespace(config=config, access=access, provider_selector=None)
    candidate = config.model_copy(deep=True)
    candidate.work.enabled = True
    with pytest.raises(ValueError, match="work"):
        commit_config(ctx, candidate, changed_paths={"heartbeat.enabled"})
    assert config.work.enabled is False
