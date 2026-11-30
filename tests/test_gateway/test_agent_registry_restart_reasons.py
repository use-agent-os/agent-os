"""Registry writes record a restart reason (G1) and a batch is one config write."""

from __future__ import annotations

from typing import Any

import pytest

from agentos.agents.registry import AgentRegistry, agent_batch_open
from agentos.gateway.config import GatewayConfig
from agentos.gateway.config_commit import ConfigRevisionMismatchError, pending_restart_metadata


def _recording_persist(monkeypatch: pytest.MonkeyPatch, *, fail: bool = False) -> list[set[str]]:
    calls: list[set[str]] = []

    def persist(config: Any, explicit_paths: set[str] | None = None) -> None:
        calls.append(set(explicit_paths or ()))
        if fail:
            raise OSError("disk full")

    monkeypatch.setattr("agentos.gateway.config_persist.persist_config", persist)
    return calls


async def test_binding_write_records_a_bindings_restart_reason() -> None:
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)
    await registry.create_agent(agent_id="ops")
    assert pending_restart_metadata(cfg) == (True, ["agents"])

    await registry.add_binding(agent_id="ops", match={"channel": "telegram"})

    assert pending_restart_metadata(cfg) == (True, ["agents", "bindings"])


async def test_session_access_write_records_its_own_restart_reason() -> None:
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)

    result = await registry.set_session_access({"visibility": "tree"})

    assert result["visibility"] == "tree"
    assert cfg.session_access.visibility == "tree"
    assert pending_restart_metadata(cfg) == (True, ["session_access"])


async def test_batch_persists_once_for_several_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = _recording_persist(monkeypatch)
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg)

    async with registry.batch():
        await registry.create_agent(agent_id="research")
        await registry.add_binding(agent_id="research", match={"channel": "slack"})

    assert len(calls) == 1
    assert {"agents", "bindings"} <= calls[0]
    assert [a.id for a in cfg.agents] == ["research"]
    assert len(cfg.bindings) == 1


async def test_batch_restores_everything_when_its_block_raises() -> None:
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)
    await registry.create_agent(agent_id="ops")
    before_agents = [a.model_dump() for a in cfg.agents]

    with pytest.raises(RuntimeError, match="stop"):
        async with registry.batch():
            await registry.create_agent(agent_id="research")
            await registry.set_session_access({"agent_to_agent": False})
            raise RuntimeError("stop")

    assert [a.model_dump() for a in cfg.agents] == before_agents
    assert cfg.session_access.agent_to_agent is True


async def test_batch_restores_config_and_records_no_reason_when_the_write_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _recording_persist(monkeypatch, fail=True)
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg)

    with pytest.raises(OSError, match="disk full"):
        async with registry.batch():
            await registry.create_agent(agent_id="research")
            await registry.add_binding(agent_id="research", match={"channel": "slack"})

    assert cfg.agents == []
    assert cfg.bindings == []
    assert pending_restart_metadata(cfg) == (False, [])


async def test_batch_sees_earlier_writes_in_the_same_block() -> None:
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)

    async with registry.batch():
        await registry.create_agent(agent_id="research")
        # Would be refused as an unknown agent if the create were not visible yet.
        await registry.add_binding(agent_id="research", match={"channel": "telegram"})

    assert [b.agent_id for b in cfg.bindings] == ["research"]


async def test_nested_batches_are_refused() -> None:
    registry = AgentRegistry(GatewayConfig(), persist_changes=False)

    async with registry.batch():
        with pytest.raises(RuntimeError, match="already open"):
            async with registry.batch():
                pass


async def test_an_agents_write_records_an_agents_restart_reason(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _recording_persist(monkeypatch)
    cfg = GatewayConfig()

    await AgentRegistry(cfg).create_agent(agent_id="research")

    assert pending_restart_metadata(cfg) == (True, ["agents"])


async def test_a_batch_refuses_a_base_revision_that_is_not_current(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = _recording_persist(monkeypatch)
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg)

    with pytest.raises(ConfigRevisionMismatchError):
        async with registry.batch(expected_revision="sha256:not-this-config"):
            await registry.create_agent(agent_id="research")  # pragma: no cover

    assert cfg.agents == []
    assert calls == []


async def test_a_batch_is_open_only_while_it_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    _recording_persist(monkeypatch)
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg)

    assert agent_batch_open(cfg) is False
    async with registry.batch():
        assert agent_batch_open(cfg) is True
    assert agent_batch_open(cfg) is False
