"""``propose_setup``: an agent files a proposal; nothing is written and nothing is decided."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import agentos.tools.builtin  # noqa: F401 - registers the builtin tools
from agentos.agents.registry import AgentRegistry
from agentos.agents.setup_schema import OPERATION_NAMES
from agentos.gateway import setup_proposals as sp
from agentos.gateway.config import GatewayConfig
from agentos.session.storage import SessionStorage
from agentos.tools.builtin import setup as setup_tool
from agentos.tools.registry import get_default_registry
from agentos.tools.types import (
    SUBAGENT_TOOL_DENY,
    CallerKind,
    ToolContext,
    ToolError,
    current_tool_context,
)

GROUP = {"channel": "telegram", "peer_kind": "group", "peer_id": "-100"}


@pytest.fixture
async def service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    writes: list[set[str]] = []
    monkeypatch.setattr(
        "agentos.gateway.config_persist.persist_config",
        lambda config, explicit_paths=None: writes.append(set(explicit_paths or ())),
    )
    storage = await SessionStorage.open(str(tmp_path / "sessions.db"))
    cfg = GatewayConfig()
    svc = sp.SetupProposalService(
        storage=storage,
        registry=AgentRegistry(cfg),
        workspace_root=tmp_path / "workspaces",
    )
    setup_tool.set_setup_proposals(svc)
    yield SimpleNamespace(svc=svc, cfg=cfg, writes=writes, storage=storage)
    setup_tool.set_setup_proposals(None)
    await storage.close()


async def _call(**kwargs: Any) -> dict[str, Any]:
    token = current_tool_context.set(
        ToolContext(
            caller_kind=CallerKind.AGENT,
            agent_id="ops",
            session_key="agent:ops:telegram-group",
        )
    )
    try:
        return json.loads(await setup_tool.propose_setup(**kwargs))
    finally:
        current_tool_context.reset(token)


def test_the_tool_is_registered_deferred_and_hidden_from_subagents() -> None:
    registry = get_default_registry()
    spec = registry.get("propose_setup")

    assert spec is not None
    assert spec.spec.defer_loading is True
    assert set(spec.spec.parameters) == {"summary", "changes"}
    assert spec.spec.required == ["summary", "changes"]
    items = spec.spec.parameters["changes"]["items"]
    assert items["properties"]["op"]["enum"] == list(OPERATION_NAMES)
    assert items["additionalProperties"] is False
    assert items["required"] == ["op"]
    assert "propose_setup" in SUBAGENT_TOOL_DENY


async def test_a_proposal_is_filed_pending_and_the_config_is_untouched(
    service: SimpleNamespace,
) -> None:
    before = service.cfg.model_dump()

    result = await _call(
        summary="Set up a research team and route the work group to it",
        changes=[
            {"op": "team.create", "prefix": "research"},
            {"op": "binding.add", "agent_id": "research-coordinator", "match": GROUP},
        ],
    )

    assert set(result) >= {"proposal_id", "status", "summary", "expires_at", "instruction"}
    assert result["proposal_id"].startswith("sp_")
    assert result["status"] == "pending"
    assert result["expires_at"].endswith("+00:00")
    assert "nothing changes until they approve" in result["instruction"]
    assert "do not report the setup as done" in result["instruction"]
    assert service.cfg.model_dump() == before
    assert service.writes == []
    stored = await service.svc.get(result["proposal_id"])
    assert stored["requester"] == {
        "agentId": "ops",
        "sessionKey": "agent:ops:telegram-group",
        "callerKind": "agent",
    }


async def test_a_refused_change_comes_back_as_a_tool_error(service: SimpleNamespace) -> None:
    with pytest.raises(ToolError, match="unknown op"):
        await _call(summary="Bad", changes=[{"op": "config.set", "path": "tools"}])
    with pytest.raises(ToolError, match="unsupported field"):
        await _call(
            summary="Bad",
            changes=[{"op": "agent.create", "agent_id": "x", "tools": {"allow": ["exec"]}}],
        )
    assert await service.svc.list_proposals() == []


async def test_without_a_service_the_tool_says_so(monkeypatch: pytest.MonkeyPatch) -> None:
    setup_tool.set_setup_proposals(None)

    with pytest.raises(ToolError, match="not available"):
        await _call(summary="x", changes=[{"op": "session_access.set", "visibility": "all"}])


async def test_without_a_tool_context_nothing_is_filed(service: SimpleNamespace) -> None:
    assert current_tool_context.get() is None

    with pytest.raises(ToolError, match="nothing was filed"):
        await setup_tool.propose_setup(
            summary="Route the group",
            changes=[{"op": "session_access.set", "visibility": "all"}],
        )

    assert await service.svc.list_proposals() == []
