from __future__ import annotations

from typing import Any

import pytest

from agentos.agents.registry import AgentRegistry
from agentos.gateway.config import AgentBinding, BindingMatch, GatewayConfig
from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.provider.model_catalog import ModelCatalog


class _FailingModelSelector:
    def __init__(self) -> None:
        self.calls = 0

    async def list_models(self) -> list[dict]:
        self.calls += 1
        raise RuntimeError("provider unavailable")


def _ctx(config: GatewayConfig, registry: AgentRegistry) -> RpcContext:
    return RpcContext(conn_id="test", config=config, agent_registry=registry)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("params", "accepted_params"),
    [
        (
            {"agentId": "ops", "sessionKey": "agent:ops:main", "timeoutMs": 100},
            {"agentId": "ops", "sessionKey": "agent:ops:main", "timeoutMs": 100},
        ),
        (
            {"agent_id": "ops", "session_key": "agent:ops:main", "timeout_ms": 100},
            {"agentId": "ops", "sessionKey": "agent:ops:main", "timeoutMs": 100},
        ),
    ],
)
async def test_agent_wait_reports_runtime_bridge_unavailable_with_compat_params(
    params: dict[str, object],
    accepted_params: dict[str, object],
) -> None:
    result = await get_dispatcher().dispatch(
        "r1",
        "agent.wait",
        params,
        RpcContext(conn_id="test", config=GatewayConfig()),
    )

    assert result.error is not None
    assert result.error.code == "agent.unavailable"
    assert result.error.details["reason"] == "runtime_bridge_unavailable"
    assert result.error.details["acceptedParams"] == accepted_params
    assert result.error.details["supportedParams"] == [
        "agentId",
        "agent_id",
        "sessionKey",
        "session_key",
        "timeoutMs",
        "timeout_ms",
    ]
    assert "agents.list" in result.error.details["availableRpcMethods"]


@pytest.mark.asyncio
@pytest.mark.parametrize("params", [{"agentId": 123}, {"sessionKey": "  "}])
async def test_agent_wait_rejects_non_string_identifiers(params: dict[str, object]) -> None:
    result = await get_dispatcher().dispatch(
        "r1",
        "agent.wait",
        params,
        RpcContext(conn_id="test", config=GatewayConfig()),
    )

    assert result.error is not None
    assert result.error.code == "INVALID_REQUEST"


@pytest.mark.asyncio
async def test_agents_rpc_list_uses_config_backed_registry() -> None:
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)
    await registry.create_agent(agent_id="ops", model="openai/test")

    result = await get_dispatcher().dispatch("r1", "agents.list", {}, _ctx(cfg, registry))

    assert result.error is None, result.error
    assert [agent["id"] for agent in result.payload["agents"]] == ["main", "ops"]
    assert result.payload["agents"][1]["model"] == "openai/test"


@pytest.mark.asyncio
async def test_agents_rpc_list_without_registry_returns_empty() -> None:
    result = await get_dispatcher().dispatch(
        "r1",
        "agents.list",
        {},
        RpcContext(conn_id="test", config=GatewayConfig()),
    )

    assert result.error is None, result.error
    assert result.payload == {"agents": []}


@pytest.mark.asyncio
async def test_models_rpc_list_without_provider_selector_returns_empty() -> None:
    result = await get_dispatcher().dispatch(
        "r1",
        "models.list",
        {},
        RpcContext(conn_id="test"),
    )

    assert result.error is None, result.error
    assert result.payload == []


@pytest.mark.asyncio
async def test_models_rpc_list_provider_failure_returns_empty() -> None:
    result = await get_dispatcher().dispatch(
        "r1",
        "models.list",
        {},
        RpcContext(conn_id="test", provider_selector=_FailingModelSelector()),
    )

    assert result.error is None, result.error
    assert result.payload == []


@pytest.mark.asyncio
async def test_models_rpc_list_uses_boot_catalog_when_provider_endpoint_fails() -> None:
    catalog = ModelCatalog()
    catalog._populate_from_opencap(
        [
            {
                "id": "minimax-m3",
                "name": "MiniMax M3",
                "contextLength": 1_048_576,
                "maxOutput": 131_072,
                "modality": {"input": ["text", "image"]},
                "pricing": {"input": 0.2541, "output": 1.0164},
            }
        ]
    )

    selector = _FailingModelSelector()
    result = await get_dispatcher().dispatch(
        "r1",
        "models.list",
        {"provider": "opencap"},
        RpcContext(
            conn_id="test",
            config=GatewayConfig(llm={"provider": "opencap", "model": "minimax-m3"}),
            provider_selector=selector,
            model_catalog=catalog,
        ),
    )

    assert result.error is None, result.error
    assert selector.calls == 0
    expected = [
        {
            "id": "minimax-m3",
            "name": "MiniMax M3",
            "provider": "opencap",
            "contextWindow": 1_048_576,
            "capabilities": ["chat", "tools", "vision"],
            "pricing": {"inputPer1k": 0.0002541, "outputPer1k": 0.0010164},
        }
    ]
    assert result.payload == expected

    vision_result = await get_dispatcher().dispatch(
        "r2",
        "models.list",
        {"provider": "opencap", "capabilities": ["vision"]},
        RpcContext(
            conn_id="test",
            config=GatewayConfig(llm={"provider": "opencap", "model": "minimax-m3"}),
            provider_selector=selector,
            model_catalog=catalog,
        ),
    )

    assert vision_result.error is None, vision_result.error
    assert vision_result.payload == expected
    assert selector.calls == 0


@pytest.mark.asyncio
async def test_agents_rpc_create_accepts_explicit_id() -> None:
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)

    result = await get_dispatcher().dispatch(
        "r1",
        "agents.create",
        {"id": "ops", "name": "Operations", "model": "openai/test"},
        _ctx(cfg, registry),
    )

    assert result.error is None, result.error
    assert result.payload["id"] == "ops"
    assert result.payload["name"] == "Operations"
    assert cfg.agents[0].model == "openai/test"


@pytest.mark.asyncio
async def test_agents_rpc_delete_removes_config_entry() -> None:
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)
    await registry.create_agent(agent_id="ops")

    result = await get_dispatcher().dispatch(
        "r1",
        "agents.delete",
        {"id": "ops"},
        _ctx(cfg, registry),
    )

    assert result.error is None, result.error
    assert result.payload == {"removedFromAllowAgents": []}
    assert cfg.agents == []


@pytest.mark.asyncio
async def test_agents_rpc_delete_prunes_allow_agents_and_reports_it(tmp_path) -> None:
    from agentos.onboarding.config_store import load_config

    cfg = GatewayConfig(
        agents=[
            {"id": "ops"},
            {"id": "lead", "subagents": {"allow_agents": ["ops", "writer"]}},
            {"id": "solo", "subagents": {"allow_agents": ["ops"]}},
        ]
    )
    cfg.config_path = str(tmp_path / "cfg.toml")
    registry = AgentRegistry(cfg)

    result = await get_dispatcher().dispatch(
        "r1", "agents.delete", {"id": "ops"}, _ctx(cfg, registry)
    )

    assert result.error is None, result.error
    assert result.payload == {"removedFromAllowAgents": ["lead", "solo"]}
    saved = {a.id: a.subagents.allow_agents for a in load_config(cfg.config_path).agents}
    assert saved == {"lead": ["writer"], "solo": []}


@pytest.mark.asyncio
async def test_a_delete_that_fails_to_persist_leaves_every_agent_as_it_was(monkeypatch) -> None:
    cfg = GatewayConfig(
        agents=[{"id": "ops"}, {"id": "lead", "subagents": {"allow_agents": ["ops"]}}]
    )
    before = [entry.model_dump() for entry in cfg.agents]
    registry = AgentRegistry(cfg, persist_changes=False)

    async def disk_full(*args: Any, **kwargs: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(registry, "_persist", disk_full)
    with pytest.raises(OSError, match="disk full"):
        await registry.delete_agent("ops")

    assert [entry.model_dump() for entry in cfg.agents] == before


@pytest.mark.asyncio
async def test_agents_rpc_create_duplicate_returns_agent_exists_code() -> None:
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)
    await registry.create_agent(agent_id="ops")

    result = await get_dispatcher().dispatch(
        "r1",
        "agents.create",
        {"id": "ops"},
        _ctx(cfg, registry),
    )

    assert result.error is not None
    assert result.error.code == "agent.exists"
    assert result.error.details == {"agentId": "ops"}


@pytest.mark.asyncio
async def test_agents_rpc_delete_main_returns_builtin_immutable() -> None:
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)

    result = await get_dispatcher().dispatch(
        "r1",
        "agents.delete",
        {"id": "main"},
        _ctx(cfg, registry),
    )

    assert result.error is not None
    assert result.error.code == "agent.builtin_immutable"


@pytest.mark.asyncio
async def test_agents_rpc_update_main_returns_builtin_immutable() -> None:
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)

    result = await get_dispatcher().dispatch(
        "r1",
        "agents.update",
        {"id": "main", "name": "renamed"},
        _ctx(cfg, registry),
    )

    assert result.error is not None
    assert result.error.code == "agent.builtin_immutable"


@pytest.mark.asyncio
async def test_agents_rpc_update_missing_returns_agent_not_found() -> None:
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)

    result = await get_dispatcher().dispatch(
        "r1",
        "agents.update",
        {"id": "ghost", "model": "openai/test"},
        _ctx(cfg, registry),
    )

    assert result.error is not None
    assert result.error.code == "agent.not_found"
    assert result.error.details == {"agentId": "ghost"}


@pytest.mark.asyncio
async def test_agents_rpc_delete_missing_returns_agent_not_found() -> None:
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)

    result = await get_dispatcher().dispatch(
        "r1",
        "agents.delete",
        {"id": "ghost"},
        _ctx(cfg, registry),
    )

    assert result.error is not None
    assert result.error.code == "agent.not_found"


@pytest.mark.asyncio
async def test_agents_rpc_update_workspace_field_persists() -> None:
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)
    await registry.create_agent(agent_id="ops")

    result = await get_dispatcher().dispatch(
        "r1",
        "agents.update",
        {"id": "ops", "workspace": "/tmp/ops"},
        _ctx(cfg, registry),
    )

    assert result.error is None, result.error
    assert cfg.agents[0].workspace == "/tmp/ops"


@pytest.mark.asyncio
async def test_agents_rpc_update_enabled_toggle_persists() -> None:
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)
    await registry.create_agent(agent_id="ops")

    result = await get_dispatcher().dispatch(
        "r1",
        "agents.update",
        {"id": "ops", "enabled": False},
        _ctx(cfg, registry),
    )

    assert result.error is None, result.error
    assert cfg.agents[0].enabled is False


@pytest.mark.asyncio
async def test_agents_rpc_update_agent_dir_camelcase_persists() -> None:
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)
    await registry.create_agent(agent_id="ops")

    result = await get_dispatcher().dispatch(
        "r1",
        "agents.update",
        {"id": "ops", "agentDir": ".agentos/ops-dir"},
        _ctx(cfg, registry),
    )

    assert result.error is None, result.error
    assert cfg.agents[0].agent_dir == ".agentos/ops-dir"


@pytest.mark.asyncio
async def test_agents_rpc_create_and_update_skills_allowlist() -> None:
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)

    created = await get_dispatcher().dispatch(
        "r1",
        "agents.create",
        {"id": "researcher", "skills": ["web-research", "summarize", "summarize"]},
        _ctx(cfg, registry),
    )
    assert created.error is None, created.error
    assert created.payload["skills"] == ["web-research", "summarize"]
    assert cfg.agents[0].skills == ["web-research", "summarize"]

    emptied = await get_dispatcher().dispatch(
        "r2", "agents.update", {"id": "researcher", "skills": []}, _ctx(cfg, registry)
    )
    assert emptied.error is None, emptied.error
    assert emptied.payload["skills"] == []
    assert cfg.agents[0].skills == []

    cleared = await get_dispatcher().dispatch(
        "r3", "agents.update", {"id": "researcher", "skills": None}, _ctx(cfg, registry)
    )
    assert cleared.error is None, cleared.error
    assert "skills" not in cleared.payload
    assert cfg.agents[0].skills is None


@pytest.mark.asyncio
async def test_agents_rpc_rejects_a_malformed_skills_value() -> None:
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)
    await registry.create_agent(agent_id="ops")

    result = await get_dispatcher().dispatch(
        "r1", "agents.update", {"id": "ops", "skills": [1, 2]}, _ctx(cfg, registry)
    )

    assert result.error is not None
    assert cfg.agents[0].skills is None


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["web-research,summarize", "", {"a": 1}, 3])
async def test_agents_rpc_rejects_a_skills_value_that_is_not_a_list(value: object) -> None:
    """A string is not split over RPC: ``""`` must not silently mean "no skills"."""
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)
    await registry.create_agent(agent_id="ops")

    updated = await get_dispatcher().dispatch(
        "r1", "agents.update", {"id": "ops", "skills": value}, _ctx(cfg, registry)
    )
    created = await get_dispatcher().dispatch(
        "r2", "agents.create", {"id": "writer", "skills": value}, _ctx(cfg, registry)
    )

    assert updated.error is not None and created.error is not None
    assert "list of skill names or null" in str(updated.error)
    assert cfg.agents[0].skills is None
    assert [entry.id for entry in cfg.agents] == ["ops"]


# -- agents.bindings.* ---------------------------------------------------------


async def _call(cfg: GatewayConfig, registry: AgentRegistry, method: str, params):
    return await get_dispatcher().dispatch("r1", method, params, _ctx(cfg, registry))


@pytest.mark.asyncio
async def test_agents_bindings_rpc_add_list_remove() -> None:
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)
    await registry.create_agent(agent_id="ops")

    added = await _call(
        cfg,
        registry,
        "agents.bindings.add",
        {
            "agentId": "ops",
            "match": {"channel": "telegram", "peerKind": "group", "peerId": "-100"},
            "comment": "ops room",
        },
    )
    assert added.error is None, added.error
    assert added.payload == {
        "binding": {
            "index": 0,
            "agentId": "ops",
            "match": {"channel": "telegram", "peerKind": "group", "peerId": "-100"},
            "tier": "peer",
            "comment": "ops room",
        },
        "restartRequired": True,
        "warnings": [],
    }
    ghost_params = {"agentId": "ghost", "match": {"channel": "slack"}}
    refused = await _call(cfg, registry, "agents.bindings.add", ghost_params)
    assert refused.error is not None and refused.error.code == "agent.not_found"
    assert "force" in refused.error.message
    assert [b.agent_id for b in cfg.bindings] == ["ops"]
    ghost = await _call(cfg, registry, "agents.bindings.add", {**ghost_params, "force": True})
    assert ghost.error is None, ghost.error
    assert ghost.payload["warnings"] and "does not exist" in ghost.payload["warnings"][0]

    listed = await _call(cfg, registry, "agents.bindings.list", {"agentId": "ops"})
    assert [b["agentId"] for b in listed.payload["bindings"]] == ["ops"]
    agents = await _call(cfg, registry, "agents.list", {"includeBindings": True})
    by_id = {a["id"]: a for a in agents.payload["agents"]}
    assert len(by_id["ops"]["bindings"]) == 1 and by_id["main"]["bindings"] == []
    plain = await _call(cfg, registry, "agents.list", {})
    assert "bindings" not in plain.payload["agents"][1]

    removed = await _call(cfg, registry, "agents.bindings.remove", {"agentId": "ghost"})
    assert removed.error is None, removed.error
    assert [b["agentId"] for b in removed.payload["removed"]] == ["ghost"]
    assert [b.agent_id for b in cfg.bindings] == ["ops"]


@pytest.mark.asyncio
async def test_agents_bindings_rpc_errors() -> None:
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)
    await registry.create_agent(agent_id="ops")
    params = {"agentId": "ops", "match": {"channel": "telegram"}}
    assert (await _call(cfg, registry, "agents.bindings.add", params)).error is None

    dup = await _call(cfg, registry, "agents.bindings.add", {**params, "agentId": "x"})
    assert dup.error is not None and dup.error.code == "agent.binding_exists"
    missing = await _call(cfg, registry, "agents.bindings.remove", {"agentId": "nobody"})
    assert missing.error is not None and missing.error.code == "agent.binding_not_found"
    for bad in (
        {"match": {"channel": "telegram"}},
        {"agentId": "ops"},
        {"agentId": "ops", "match": {"channel": "telegram", "role": "admin"}},
        {"agentId": "ops", "match": {"channel": "telegram", "peerId": "1"}},
        {"agentId": "ops", "match": {"channel": "slack"}, "force": "yes"},
    ):
        result = await _call(cfg, registry, "agents.bindings.add", bad)
        assert result.error is not None, bad
    empty = await _call(cfg, registry, "agents.bindings.remove", {})
    assert empty.error is not None


@pytest.mark.asyncio
async def test_agents_bindings_remove_by_index_keeps_the_identical_winner() -> None:
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)
    await registry.create_agent(agent_id="ops")
    rule = AgentBinding(agent_id="ops", match=BindingMatch(channel="telegram"))
    cfg.bindings = [rule, rule.model_copy(deep=True)]

    stale = await _call(
        cfg, registry, "agents.bindings.remove", {"index": 1, "agentId": "someone-else"}
    )
    assert stale.error is not None and stale.error.code == "agent.binding_not_found"
    for bad in ({"index": "1"}, {"index": True}):
        assert (await _call(cfg, registry, "agents.bindings.remove", bad)).error is not None
    removed = await _call(
        cfg,
        registry,
        "agents.bindings.remove",
        {"index": 1, "agentId": "ops", "match": {"channel": "telegram"}},
    )
    assert removed.error is None, removed.error
    assert [b["index"] for b in removed.payload["removed"]] == [1]
    assert cfg.bindings == [rule]


@pytest.mark.asyncio
async def test_registry_binding_errors_are_typed() -> None:
    from agentos.gateway.bindings import BindingExistsError, UnknownBindingAgentError

    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)
    with pytest.raises(UnknownBindingAgentError):
        await registry.add_binding(agent_id="ghost", match={"channel": "slack"})
    await registry.add_binding(agent_id="main", match={"channel": "slack"})
    with pytest.raises(BindingExistsError):
        # The message no longer decides the error code.
        await registry.add_binding(agent_id="main", match={"channel": "slack"}, force=True)
    assert issubclass(BindingExistsError, ValueError)


@pytest.mark.asyncio
async def test_binding_writes_roll_back_when_persisting_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)
    await registry.add_binding(agent_id="main", match={"channel": "slack"})
    before = list(cfg.bindings)

    async def fail(_paths: Any = None) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(registry, "_persist", fail)
    with pytest.raises(OSError):
        await registry.add_binding(agent_id="main", match={"channel": "telegram"})
    assert cfg.bindings == before
    for remove in (
        registry.remove_bindings(agent_id="main"),
        registry.remove_binding_at(0),
    ):
        with pytest.raises(OSError):
            await remove
        assert cfg.bindings == before


@pytest.mark.asyncio
async def test_agents_rpc_create_and_update_accept_subagents() -> None:
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)
    ctx = _ctx(cfg, registry)

    created = await get_dispatcher().dispatch(
        "r1",
        "agents.create",
        {"id": "lead", "subagents": {"allow_agents": ["helper"], "delegation_mode": "prefer"}},
        ctx,
    )
    assert created.error is None, created.error
    assert created.payload["subagents"]["allow_agents"] == ["helper"]
    assert created.payload["createdVia"] == "operator"
    assert cfg.agents[0].subagents.delegation_mode == "prefer"

    updated = await get_dispatcher().dispatch(
        "r2", "agents.update", {"id": "lead", "subagents": {"allow_agents": []}}, ctx
    )
    assert updated.error is None, updated.error
    assert updated.payload["subagents"] == {"allow_agents": [], "cascade_on_parent_kill": True}
    assert cfg.agents[0].subagents.delegation_mode is None


@pytest.mark.asyncio
async def test_agents_rpc_clears_a_child_limit_by_leaving_it_out_of_the_block(tmp_path) -> None:
    # What the web console's agent form sends: the whole block, less the limit.
    from agentos.onboarding.config_store import load_config

    cfg = GatewayConfig(
        config_path=str(tmp_path / "agentos.toml"),
        agents=[
            {"id": "lead", "subagents": {"allow_agents": ["ops"], "max_concurrent_children": 5}}
        ],
    )
    ctx = _ctx(cfg, AgentRegistry(cfg))

    listed = await get_dispatcher().dispatch("r1", "agents.list", {}, ctx)
    block = next(a for a in listed.payload["agents"] if a["id"] == "lead")["subagents"]
    assert block.pop("max_concurrent_children") == 5
    cleared = await get_dispatcher().dispatch(
        "r2", "agents.update", {"id": "lead", "subagents": block}, ctx
    )
    assert cleared.error is None, cleared.error
    assert "max_concurrent_children" not in cleared.payload["subagents"]
    saved = load_config(cfg.config_path).agents[0].subagents
    assert saved.max_concurrent_children is None
    assert saved.allow_agents == ["ops"]

    refused = await get_dispatcher().dispatch(
        "r3", "agents.update", {"id": "lead", "subagents": {"max_concurrent_children": 0}}, ctx
    )
    assert refused.error is not None


@pytest.mark.asyncio
async def test_agents_rpc_rejects_a_malformed_subagents_block() -> None:
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)
    ctx = _ctx(cfg, registry)
    bad = await get_dispatcher().dispatch(
        "r1", "agents.create", {"id": "lead", "subagents": {"delegation_mode": "always"}}, ctx
    )
    assert bad.error is not None
    assert cfg.agents == []


@pytest.mark.asyncio
async def test_agent_provider_is_validated_and_can_be_cleared():
    cfg = GatewayConfig()
    ctx = _ctx(cfg, AgentRegistry(cfg, persist_changes=False))
    dispatch = get_dispatcher().dispatch
    result = await dispatch(
        "c",
        "agents.create",
        {
            "id": "local",
            "provider": " Ollama ",
            "model": "qwen3:8b",
        },
        ctx,
    )
    assert result.error is None
    assert result.payload["provider"] == "ollama"
    for patch in ({"provider": "unknown"}, {"model": None}, {"provider": "claude_cli"}):
        invalid = await dispatch("u", "agents.update", {"id": "local", **patch}, ctx)
        assert invalid.error is not None
        assert cfg.agents[0].provider == "ollama"
        assert cfg.agents[0].model == "qwen3:8b"
    cleared = await dispatch("u", "agents.update", {"id": "local", "provider": None}, ctx)
    assert cleared.error is None
    assert cleared.payload.get("provider") is None
    assert cfg.agents[0].model == "qwen3:8b"
