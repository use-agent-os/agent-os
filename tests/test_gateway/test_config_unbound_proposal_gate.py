"""``agents``, ``bindings``, ``session_access``, ``agents_defaults`` and a channel's ``agent_id`` /
``setup_approvers`` need a proved operator.

A setup proposal is how an agent asks for these. An ``unbound`` connection
proves nothing (an agent process that lost its token is unbound), so it cannot
write them through ``config.set`` / ``config.patch`` / ``config.apply`` or the
registry RPCs either: that would walk around the proposal gate. The operator,
and a console that proved the operator file, still can.
"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.agents.registry import AgentRegistry
from agentos.gateway.access import ConnectionSurface
from agentos.gateway.agent_surface import AgentBinding, get_agent_surface
from agentos.gateway.auth import AccessContext
from agentos.gateway.config import ChannelsConfig, GatewayConfig
from agentos.gateway.config_commit import commit_config
from agentos.gateway.config_persist import persist_config, set_runtime_overrides
from agentos.gateway.rpc import RpcContext, get_dispatcher

VIAS = ("unbound", "token", "process", "window")


@pytest.fixture(autouse=True)
def _clean() -> Any:
    set_runtime_overrides({})
    get_agent_surface().reset()
    yield
    get_agent_surface().reset()
    set_runtime_overrides({})


@pytest.fixture
def config(tmp_path: Path) -> GatewayConfig:
    cfg = GatewayConfig(state_dir=str(tmp_path / "state"))
    cfg.config_path = str(tmp_path / "cfg.toml")
    persist_config(cfg)
    return cfg


def _access(via: str | None) -> AccessContext:
    return AccessContext(
        surface=ConnectionSurface.CONTROL,
        admitted=True,
        credential_verified=via is None,
        agent=AgentBinding(via=via) if via else None,
    )


async def _rpc(config: GatewayConfig, via: str | None, method: str, params: dict[str, Any]):
    ctx = RpcContext(
        conn_id="c",
        access=_access(via),
        config=config,
        agent_registry=AgentRegistry(config, persist_changes=False),
    )
    return await get_dispatcher().dispatch("r", method, params, ctx)


PATHS = [
    ("agents", [{"id": "helper", "name": "Helper"}]),
    ("bindings", [{"agent_id": "main", "match": {"channel": "telegram"}}]),
    ("session_access", {"visibility": "self"}),
    ("agents_defaults", {"subagents": {"allow_agents": ["*"], "delegation_mode": "prefer"}}),
]


@pytest.mark.parametrize("via", VIAS)
@pytest.mark.parametrize(("path", "value"), PATHS)
async def test_config_set_refuses_the_proposal_gated_roots_to_any_agent_binding(
    config: GatewayConfig, via: str, path: str, value: Any
) -> None:
    before = config.model_dump(mode="python")[path]

    res = await _rpc(config, via, "config.set", {"path": path, "value": value})

    assert res.ok is False, res.payload
    assert path in res.error.message
    assert config.model_dump(mode="python")[path] == before


@pytest.mark.parametrize(("path", "value"), PATHS)
async def test_the_proved_operator_may_still_set_them(
    config: GatewayConfig, path: str, value: Any
) -> None:
    res = await _rpc(config, None, "config.set", {"path": path, "value": value})
    assert res.ok, res.error


@pytest.mark.parametrize("via", VIAS)
async def test_config_patch_and_apply_cannot_carry_them_either(
    config: GatewayConfig, via: str
) -> None:
    patched = await _rpc(
        config, via, "config.patch", {"patch": {"agents": [{"id": "helper", "name": "Helper"}]}}
    )
    assert patched.ok is False
    full = config.model_dump(mode="json")
    full["session_access"] = {"visibility": "self"}
    applied = await _rpc(config, via, "config.apply", {"config": full})
    assert applied.ok is False
    assert config.agents == []
    assert config.session_access.visibility == "all"


async def test_an_unbound_connection_keeps_its_other_settings(config: GatewayConfig) -> None:
    res = await _rpc(config, "unbound", "config.set", {"path": "heartbeat.enabled", "value": True})
    assert res.ok, res.error


def _with_channel(config: GatewayConfig, agent_id: str | None) -> GatewayConfig:
    candidate = config.model_copy(deep=True)
    entry: dict[str, Any] = {"name": "tg", "type": "telegram", "token": "t"}
    if agent_id:
        entry["agent_id"] = agent_id
    candidate.channels = ChannelsConfig.model_validate({"channels": [entry]})
    return candidate


@pytest.mark.parametrize("via", VIAS)
def test_a_channels_agent_id_is_gated_for_every_agent_binding(
    config: GatewayConfig, via: str
) -> None:
    ctx = SimpleNamespace(config=config, access=_access(via), provider_selector=None)
    with pytest.raises(ValueError, match=r"channels\.channels\.tg\.agent_id"):
        commit_config(ctx, _with_channel(config, "helper"))
    assert config.channels.channels == []


def test_an_unbound_console_can_still_add_a_channel_that_names_no_agent(
    config: GatewayConfig,
) -> None:
    ctx = SimpleNamespace(config=config, access=_access("unbound"), provider_selector=None)
    commit_config(ctx, _with_channel(config, None))
    assert [c.name for c in config.channels.channels] == ["tg"]


@pytest.mark.parametrize("via", ("unbound", "token"))
async def test_the_registry_rpcs_refuse_an_unproved_connection(
    config: GatewayConfig, via: str
) -> None:
    for method, params in (
        ("agents.create", {"id": "helper", "name": "Helper"}),
        ("agents.bindings.add", {"agentId": "main", "match": {"channel": "telegram"}}),
    ):
        res = await _rpc(config, via, method, params)
        assert res.ok is False and res.error.code == "agent.operator_required"
        assert res.error.details["via"] == via
    assert config.agents == [] and config.bindings == []


def _with_approvers(config: GatewayConfig, approvers: list[str]) -> GatewayConfig:
    candidate = config.model_copy(deep=True)
    entry = {"name": "tg", "type": "telegram", "token": "t", "setup_approvers": approvers}
    candidate.channels = ChannelsConfig.model_validate({"channels": [entry]})
    return candidate


@pytest.mark.parametrize("via", VIAS)
def test_an_unbound_writer_cannot_add_itself_as_a_setup_approver(
    config: GatewayConfig, via: str
) -> None:
    # A new entry that already lists an approver, and the approver added to an existing entry.
    ctx = SimpleNamespace(config=config, access=_access(via), provider_selector=None)
    with pytest.raises(ValueError, match=r"channels\.channels\.tg\.setup_approvers"):
        commit_config(ctx, _with_approvers(config, ["123"]))
    assert config.channels.channels == []

    operator = SimpleNamespace(config=config, access=_access(None), provider_selector=None)
    commit_config(operator, _with_approvers(config, []))
    ctx = SimpleNamespace(config=config, access=_access(via), provider_selector=None)
    with pytest.raises(ValueError, match=r"channels\.channels\.tg\.setup_approvers"):
        commit_config(ctx, _with_approvers(config, ["123"]))
    assert config.channels.channels[0].setup_approvers == []


def test_the_operator_sets_setup_approvers(config: GatewayConfig) -> None:
    ctx = SimpleNamespace(config=config, access=_access(None), provider_selector=None)
    commit_config(ctx, _with_approvers(config, ["123"]))
    assert config.channels.channels[0].setup_approvers == ["123"]


async def _files_set(config: GatewayConfig, tmp_path: Path, via: str | None, **extra: Any):
    registry = AgentRegistry(config, persist_changes=False)
    ctx = RpcContext(
        conn_id="c",
        access=_access(via)
        if via is None
        else AccessContext(
            surface=ConnectionSurface.CONTROL,
            admitted=True,
            credential_verified=False,
            agent=AgentBinding(via=via, **extra),
        ),
        config=config,
        agent_registry=registry,
    )
    params = {"agentId": "helper", "name": "SOUL.md", "content": "be nice"}
    return await get_dispatcher().dispatch("r", "agents.files.set", params, ctx), registry


@pytest.mark.parametrize("via", ("unbound", "window", "process"))
async def test_agents_files_set_refuses_another_agents_files(
    config: GatewayConfig, tmp_path: Path, via: str
) -> None:
    res, _ = await _files_set(config, tmp_path, via)
    assert res.ok is False and res.error.code == "agent.operator_required"


async def test_an_agent_token_may_not_write_a_different_agents_files(
    config: GatewayConfig, tmp_path: Path
) -> None:
    res, _ = await _files_set(config, tmp_path, "token", agent_id="main", session_key="k")
    assert res.ok is False and res.error.code == "agent.operator_required"


async def test_the_operator_and_the_agent_itself_may_write_agent_files(
    config: GatewayConfig, tmp_path: Path
) -> None:
    from agentos.gateway.rpc_agents import _refuse_foreign_agent_files

    operator = RpcContext(conn_id="c", access=_access(None), config=config)
    _refuse_foreign_agent_files(operator, "helper")
    own = RpcContext(
        conn_id="c",
        access=AccessContext(
            surface=ConnectionSurface.CONTROL,
            admitted=True,
            credential_verified=False,
            agent=AgentBinding(via="token", agent_id="helper", session_key="k"),
        ),
        config=config,
    )
    _refuse_foreign_agent_files(own, "helper")
