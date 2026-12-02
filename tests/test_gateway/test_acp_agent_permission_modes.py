"""``[acp].agent_permission_modes`` is the owner's alone, like ``[acp].permission_mode``.

It lets one agent's coding harnesses edit and run commands without asking anyone,
so an agent's connection, and a connection that proved nothing (``unbound``),
cannot write it; an edit of the config file waits for ``agentos config reload``;
a restart does not apply such an edit either; and the proved operator's write
applies to the next spawn.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import tomli_w

from agentos import env_policy
from agentos.config_roots import OPERATOR_ONLY_CONFIG_ROOTS, UNBOUND_REFUSED_CONFIG_ROOTS
from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import AgentBinding, get_agent_surface
from agentos.gateway.auth import AccessContext
from agentos.gateway.config import GatewayConfig
from agentos.gateway.config_approval import enforce_approval
from agentos.gateway.config_commit import reload_config_from_disk
from agentos.gateway.config_persist import set_runtime_overrides
from agentos.gateway.rpc import RpcContext, get_dispatcher

LOOSER = {"researcher": "approve-all"}
WRITES: list[tuple[str, dict[str, Any]]] = [
    ("config.set", {"path": "acp.agent_permission_modes", "value": LOOSER}),
    ("config.set", {"path": "acp.agent_permission_modes.researcher", "value": "approve-all"}),
    ("config.patch", {"patch": {"acp": {"agent_permission_modes": LOOSER}}}),
]


@pytest.fixture(autouse=True)
def _clean() -> Any:
    set_runtime_overrides({})
    get_agent_surface().reset()
    yield
    get_agent_surface().reset()
    set_runtime_overrides({})


def _ctx(config: GatewayConfig | None, via: str | None) -> RpcContext:
    access = AccessContext(
        surface=ConnectionSurface.CONTROL,
        admitted=True,
        credential_verified=via is None,
        agent=AgentBinding(via=via) if via else None,
    )
    return RpcContext(conn_id="c", access=access, config=config)


def _running(tmp_path: Path) -> tuple[Path, GatewayConfig]:
    path = tmp_path / "agentos.toml"
    path.write_text(
        tomli_w.dumps(GatewayConfig(state_dir=str(tmp_path / "state")).to_toml_dict()),
        encoding="utf-8",
    )
    config = GatewayConfig.load(path)
    enforce_approval(config)
    return path, config


def test_the_key_is_in_every_table_the_gateway_wide_mode_is_in() -> None:
    assert "acp.permission_mode" in OPERATOR_ONLY_CONFIG_ROOTS
    assert "acp.agent_permission_modes" in OPERATOR_ONLY_CONFIG_ROOTS
    # Refused to unbound too: it is what lets a harness run without asking.
    assert "acp.agent_permission_modes" in UNBOUND_REFUSED_CONFIG_ROOTS


def test_the_environment_spelling_is_not_writable() -> None:
    assert env_policy.is_writable("AGENTOS_GATEWAY_ACP__AGENT_PERMISSION_MODES") is False


def test_agent_ids_are_canonical() -> None:
    config = GatewayConfig.model_validate({"acp": {"agent_permission_modes": {"Default": "ask"}}})
    assert config.acp.agent_permission_modes == {"main": "ask"}


@pytest.mark.asyncio
@pytest.mark.parametrize("via", ["token", "process", "window", "unbound"])
@pytest.mark.parametrize(("method", "params"), WRITES)
async def test_an_agent_or_unbound_connection_cannot_write_it(
    tmp_path: Path, via: str, method: str, params: dict[str, Any]
) -> None:
    _path, running = _running(tmp_path)

    res = await get_dispatcher().dispatch("r", method, params, _ctx(running, via))

    assert not res.ok, (via, method)
    assert res.error is not None and "acp" in res.error.message
    assert running.acp.agent_permission_modes == {}


@pytest.mark.asyncio
async def test_the_proved_operator_writes_it_and_it_applies_at_once(tmp_path: Path) -> None:
    _path, running = _running(tmp_path)

    res = await get_dispatcher().dispatch(
        "r",
        "config.set",
        {"path": "acp.agent_permission_modes", "value": LOOSER},
        _ctx(running, None),
    )

    assert res.ok, res.error
    assert running.acp.agent_permission_modes == LOOSER
    # Read by every spawn from the live config: no restart is asked for.
    assert not (res.payload or {}).get("restartRequired"), res.payload


def test_a_file_edit_waits_for_config_reload(tmp_path: Path) -> None:
    path, running = _running(tmp_path)
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    data.setdefault("acp", {})["agent_permission_modes"] = LOOSER
    path.write_text(tomli_w.dumps(data), encoding="utf-8")

    result = reload_config_from_disk(SimpleNamespace(config=running, provider_selector=None))
    assert any(p.startswith("acp.agent_permission_modes") for p in result.held_paths)
    assert running.acp.agent_permission_modes == {}
    # A restart does not apply it either.
    restarted = GatewayConfig.load(path)
    assert "acp.agent_permission_modes" in enforce_approval(restarted)
    assert restarted.acp.agent_permission_modes == {}

    # `agentos config reload` (the operator's config.reload) does.
    reload_config_from_disk(
        SimpleNamespace(config=running, provider_selector=None), include_operator_only=True
    )
    assert running.acp.agent_permission_modes == LOOSER
