from __future__ import annotations

import pytest

from agentos.agents.registry import AgentRegistry
from agentos.agents.scope import resolve_agent_workspace_dir
from agentos.gateway.config import AgentEntryConfig, GatewayConfig


@pytest.mark.asyncio
async def test_registry_lists_builtin_and_configured_agents() -> None:
    cfg = GatewayConfig(agents=[AgentEntryConfig(id="ops", model="openai/test")])
    registry = AgentRegistry(cfg, persist_changes=False)

    agents = await registry.list_agents()

    assert [agent["id"] for agent in agents] == ["main", "ops"]
    assert agents[0]["isBuiltin"] is True
    assert agents[1]["model"] == "openai/test"


@pytest.mark.asyncio
async def test_registry_create_and_delete_mutates_config_without_persisting() -> None:
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)

    created = await registry.create_agent(agent_id="Ops Team", model="openai/test")
    await registry.delete_agent("ops-team")

    assert created["id"] == "ops-team"
    assert cfg.agents == []


@pytest.mark.asyncio
async def test_registry_rejects_builtin_main_mutation() -> None:
    registry = AgentRegistry(GatewayConfig(), persist_changes=False)

    with pytest.raises(ValueError, match="builtin agent"):
        await registry.create_agent(agent_id="main")


def test_resolve_agent_workspace_dir_uses_configured_agent_workspace(tmp_path) -> None:
    root = tmp_path / "root"
    agent_workspace = tmp_path / "ops-workspace"
    cfg = GatewayConfig(
        workspace_dir=str(root),
        agents=[AgentEntryConfig(id="ops", workspace=str(agent_workspace))],
    )

    assert resolve_agent_workspace_dir("ops", cfg) == agent_workspace
    assert resolve_agent_workspace_dir("main", cfg) == root


@pytest.mark.asyncio
async def test_registry_create_with_subagents_and_provenance() -> None:
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)

    created = await registry.create_agent(
        agent_id="lead",
        subagents={"allow_agents": ["helper"], "delegation_mode": "suggest"},
        created_via="template",
        created_by="team",
    )

    assert created["subagents"] == {
        "allow_agents": ["helper"],
        "cascade_on_parent_kill": True,
        "delegation_mode": "suggest",
    }
    assert (created["createdVia"], created["createdBy"]) == ("template", "team")
    assert cfg.agents[0].subagents.delegation_mode == "suggest"


@pytest.mark.asyncio
async def test_registry_summary_omits_new_fields_when_unset() -> None:
    registry = AgentRegistry(GatewayConfig(), persist_changes=False)
    created = await registry.create_agent(agent_id="plain")
    assert not {"subagents", "createdVia", "createdBy"} & set(created)


@pytest.mark.asyncio
async def test_registry_update_sets_replaces_and_clears_subagents() -> None:
    cfg = GatewayConfig(agents=[AgentEntryConfig(id="lead")])
    registry = AgentRegistry(cfg, persist_changes=False)

    updated = await registry.update_agent("lead", subagents={"allow_agents": []})
    assert updated["subagents"]["allow_agents"] == []
    updated = await registry.update_agent("lead", subagents={"delegation_mode": "off"})
    assert updated["subagents"] == {"cascade_on_parent_kill": True, "delegation_mode": "off"}
    updated = await registry.update_agent("lead", subagents=None)
    assert "subagents" not in updated
    assert cfg.agents[0].subagents is None


@pytest.mark.asyncio
async def test_registry_rejects_an_invalid_delegation_mode() -> None:
    registry = AgentRegistry(
        GatewayConfig(agents=[AgentEntryConfig(id="lead")]), persist_changes=False
    )
    with pytest.raises(ValueError):
        await registry.update_agent("lead", subagents={"delegation_mode": "always"})
    with pytest.raises(ValueError, match="object"):
        await registry.update_agent("lead", subagents="nope")


@pytest.mark.asyncio
async def test_create_agents_is_all_or_nothing() -> None:
    cfg = GatewayConfig(agents=[AgentEntryConfig(id="taken")])
    registry = AgentRegistry(cfg, persist_changes=False)

    with pytest.raises(ValueError, match="already exists"):
        await registry.create_agents([AgentEntryConfig(id="fresh"), AgentEntryConfig(id="taken")])
    with pytest.raises(ValueError, match="already exists"):
        await registry.create_agents([AgentEntryConfig(id="dup"), AgentEntryConfig(id="dup")])
    with pytest.raises(ValueError, match="builtin"):
        await registry.create_agents([AgentEntryConfig(id="fresh"), AgentEntryConfig(id="main")])
    assert [a.id for a in cfg.agents] == ["taken"]

    summaries = await registry.create_agents([AgentEntryConfig(id="a"), AgentEntryConfig(id="b")])
    assert [s["id"] for s in summaries] == ["a", "b"]
    assert [a.id for a in cfg.agents] == ["taken", "a", "b"]


@pytest.mark.asyncio
async def test_create_agents_restores_the_config_when_persisting_fails(monkeypatch) -> None:
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)

    async def _fail(*_a, **_k) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(registry, "_persist", _fail)
    with pytest.raises(OSError):
        await registry.create_agents([AgentEntryConfig(id="a")])
    assert cfg.agents == []
