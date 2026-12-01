"""A custom agent team proposed from chat: filed, applied, counted once and undone whole."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from agentos.agents.registry import AgentRegistry
from agentos.gateway import setup_proposals as sp
from agentos.gateway.config import GatewayConfig
from agentos.session.storage import SessionStorage
from agentos.tools.builtin.setup import _applied_reply

OPERATOR = sp.Decider(conn_id="console-1", surface="control")

ROLES = [
    {"id": "cmo", "name": "CMO", "persona": "Brand-first and decisive.", "avatar": "📣"},
    {"id": "researcher", "skills": ["web-research"]},
    {"id": "content", "model": "openrouter/anthropic/claude-haiku-5.5"},
    {"id": "designer", "avatar": "https://example.com/d.png"},
    {"id": "seo", "skills": ["seo-audit"]},
    {"id": "reviewer", "instructions": "Check every claim against a source."},
]
TEAM = {"op": "team.create", "prefix": "acme", "roles": ROLES}
IDS = ["acme-cmo", "acme-researcher", "acme-content", "acme-designer", "acme-seo", "acme-reviewer"]


@pytest.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        "agentos.gateway.config_persist.persist_config", lambda config, explicit_paths=None: None
    )
    storage = await SessionStorage.open(str(tmp_path / "sessions.db"))
    cfg = GatewayConfig(agents=[{"id": "ops", "workspace": str(tmp_path / "ops-ws")}])
    service = sp.SetupProposalService(
        storage=storage, registry=AgentRegistry(cfg), workspace_root=tmp_path / "workspaces"
    )
    yield SimpleNamespace(service=service, cfg=cfg, root=tmp_path)
    await storage.close()


async def _file(env: Any, changes: list[dict[str, Any]]) -> dict[str, Any]:
    return await env.service.propose(
        summary="Set up a marketing company",
        changes=changes,
        agent_id="main",
        session_key="agent:main:main",
        caller_kind="web",
    )


async def _approve(env: Any, view: dict[str, Any]) -> dict[str, Any]:
    return await env.service.approve(view["id"], content_hash=view["contentHash"], decider=OPERATOR)


async def test_a_marketing_company_plus_nine_routes_is_one_proposal(env) -> None:
    routes = [
        {
            "op": "binding.add",
            "agent_id": IDS[n % len(IDS)],
            "match": {"channel": "telegram", "peer_kind": "group", "peer_id": str(-100 - n)},
        }
        for n in range(9)
    ]

    view = await _file(env, [TEAM, *routes])

    assert view["status"] == "pending"
    assert len(view["operations"]) == 10
    assert view["affected"]["agents"] == sorted(IDS)
    assert view["requiresConsole"] is False
    assert view["risks"][0] == (
        "lets acme-cmo hand work to acme-researcher, acme-content, acme-designer, acme-seo, "
        "acme-reviewer"
    )

    applied = await _approve(env, view)

    assert applied["status"] == "applied"
    by_id = {entry.id: entry for entry in env.cfg.agents}
    assert [agent_id for agent_id in by_id if agent_id != "ops"] == IDS
    assert by_id["acme-cmo"].subagents is not None
    assert by_id["acme-cmo"].subagents.allow_agents == IDS[1:]
    assert by_id["acme-content"].model == "openrouter/anthropic/claude-haiku-5.5"
    assert by_id["acme-seo"].skills == ["seo-audit"]
    ws = env.root / "workspaces"
    assert (ws / "acme-cmo" / "SOUL.md").read_text(encoding="utf-8") == (
        "Brand-first and decisive.\n"
    )
    assert "Emoji: 📣" in (ws / "acme-cmo" / "IDENTITY.md").read_text(encoding="utf-8")
    assert (ws / "acme-reviewer" / "AGENTS.md").read_text(encoding="utf-8") == (
        "Check every claim against a source.\n"
    )


async def test_an_unknown_skill_is_refused_when_filed(env) -> None:
    env.service.set_skill_names(lambda: ["web-research", "agentos"])

    with pytest.raises(sp.SetupProposalError, match="unknown skill.*seo-audit") as caught:
        await _file(env, [TEAM])

    assert caught.value.code == "invalid_operation"
    assert caught.value.details == {"unknownSkills": ["seo-audit"]}
    assert [entry.id for entry in env.cfg.agents] == ["ops"]

    env.service.set_skill_names(lambda: ["web-research", "seo-audit"])
    assert (await _file(env, [TEAM]))["status"] == "pending"


async def test_thirteen_roles_are_refused_when_filed(env) -> None:
    team = {"op": "team.create", "roles": [{"id": f"role{n}"} for n in range(13)]}
    with pytest.raises(sp.SetupProposalError, match="at most 12 roles"):
        await _file(env, [team])


async def test_undo_removes_the_whole_custom_team(env) -> None:
    applied = await _approve(env, await _file(env, [TEAM]))

    undone = await env.service.revert(applied["id"], decider=OPERATOR)

    assert undone["status"] == "applied"
    assert undone["result"]["applied"][0]["removedAgents"] == list(reversed(IDS))
    assert [entry.id for entry in env.cfg.agents] == ["ops"]
    # As for the preset team, the workspaces stay on disk.
    assert (env.root / "workspaces" / "acme-cmo" / "SOUL.md").is_file()


async def test_persona_set_through_a_proposal_respects_overwrite(env) -> None:
    ops_ws = env.root / "ops-ws"
    ops_ws.mkdir()
    (ops_ws / "SOUL.md").write_text("original", encoding="utf-8")
    change = {"op": "agent.persona.set", "agent_id": "ops", "persona": "New voice."}

    with pytest.raises(sp.SetupProposalError, match="overwrite"):
        await _file(env, [change])

    view = await _file(env, [{**change, "overwrite": True}])
    assert view["changes"] == []
    assert view["risks"] == [
        "rewrites SOUL.md in ops's workspace (Undo leaves these files as they are)"
    ]
    # Overwriting an existing agent's files rewrites its system prompt: the console decides.
    assert view["requiresConsole"] is True

    applied = await _approve(env, view)

    assert applied["status"] == "applied"
    assert (ops_ws / "SOUL.md").read_text(encoding="utf-8") == "New voice.\n"


async def test_a_failed_apply_puts_back_an_overwritten_persona(env) -> None:
    ops_ws = env.root / "ops-ws"
    ops_ws.mkdir()
    (ops_ws / "SOUL.md").write_text("original", encoding="utf-8")
    view = await _file(
        env,
        [
            {"op": "agent.persona.set", "agent_id": "ops", "persona": "x", "overwrite": True},
            TEAM,
        ],
    )

    async def _disk_full(entries: Any) -> Any:
        raise OSError("disk full")

    # The persona and the team's workspaces are written, then the config write fails.
    env.service.registry.create_agents = _disk_full

    with pytest.raises(sp.SetupProposalError, match="disk full"):
        await _approve(env, view)

    assert (ops_ws / "SOUL.md").read_text(encoding="utf-8") == "original"
    assert not (env.root / "workspaces" / "acme-cmo").exists()


async def _file_as(env: Any, agent_id: str, changes: list[dict[str, Any]]) -> dict[str, Any]:
    return await env.service.propose(
        summary="Change a persona",
        changes=changes,
        agent_id=agent_id,
        session_key=f"agent:{agent_id}:main",
        caller_kind="web",
    )


@pytest.mark.parametrize(
    ("requester", "change", "console"),
    [
        # The requesting agent's own persona, with or without overwrite.
        ("ops", {"persona": "Me, louder."}, True),
        ("ops", {"persona": "Me, louder.", "overwrite": True}, True),
        # Another existing agent, with or without overwrite: its workspace is
        # empty here, but a first AGENTS.md or SOUL.md is still its system prompt.
        ("main", {"persona": "New voice."}, True),
        ("main", {"persona": "New voice.", "overwrite": True}, True),
    ],
)
async def test_persona_set_needs_the_console_like_agent_set(
    env, requester: str, change: dict[str, Any], console: bool
) -> None:
    view = await _file_as(
        env, requester, [{"op": "agent.persona.set", "agent_id": "ops", **change}]
    )

    assert view["requiresConsole"] is console
    if requester == "ops":
        assert "changes the requesting agent's own persona files (ops)" in view["risks"]
    if console:
        chat = sp.Decider(conn_id="tg", surface="channel", channel="telegram", sender_id="1")
        with pytest.raises(sp.SetupProposalError) as caught:
            await env.service.approve(view["id"], content_hash=view["contentHash"], decider=chat)
        assert caught.value.code == "console_required"


async def test_persona_set_on_an_agent_created_in_the_same_proposal_needs_no_console(
    env,
) -> None:
    view = await _file(
        env,
        [
            TEAM,
            {
                "op": "agent.persona.set",
                "agent_id": "acme-cmo",
                "persona": "Calmer.",
                "overwrite": True,
            },
        ],
    )

    assert view["requiresConsole"] is False
    await _approve(env, view)
    assert (env.root / "workspaces" / "acme-cmo" / "SOUL.md").read_text(
        encoding="utf-8"
    ) == "Calmer.\n"


async def test_persona_set_on_main_is_refused_with_a_clear_reason(env) -> None:
    for agent_id in ("main", "default"):
        with pytest.raises(sp.SetupProposalError, match="cannot change main") as caught:
            await _file(env, [{"op": "agent.persona.set", "agent_id": agent_id, "persona": "x"}])
        assert caught.value.code == "invalid_operation"


async def test_a_persona_only_proposal_writes_no_config_and_has_no_undo(
    env, monkeypatch: pytest.MonkeyPatch
) -> None:
    writes: list[set[str]] = []
    monkeypatch.setattr(
        "agentos.gateway.config_persist.persist_config",
        lambda config, explicit_paths=None: writes.append(set(explicit_paths or ())),
    )
    view = await _file(env, [{"op": "agent.persona.set", "agent_id": "ops", "persona": "Dry."}])

    applied = await _approve(env, view)

    assert applied["status"] == "applied"
    assert (env.root / "ops-ws" / "SOUL.md").read_text(encoding="utf-8") == "Dry.\n"
    # Nothing in the config changed, so the file (and its backups) is left alone.
    assert writes == []
    with pytest.raises(sp.SetupProposalError, match="changed no config") as caught:
        await env.service.revert(applied["id"], decider=OPERATOR)
    assert caught.value.code == "not_revertable"
    with pytest.raises(sp.SetupProposalError, match="changed no config"):
        await env.service.propose_revert(
            applied["id"], agent_id="main", session_key="agent:main:main", caller_kind="web"
        )
    # A proposal that also changes config still writes it once, and its Undo still works.
    team = await _approve(env, await _file(env, [TEAM]))
    assert len(writes) == 1
    assert (await env.service.revert(team["id"], decider=OPERATOR))["status"] == "applied"


def test_the_tool_reply_offers_no_undo_for_a_persona_only_proposal() -> None:
    view = {"id": "sp_1", "status": "applied", "summary": "s", "changes": [], "result": {}}
    reply = json.loads(_applied_reply(view, {}))

    assert "undo" not in reply
    assert "there is no Undo" in reply["instruction"]
    assert "no Undo" in sp._auto_notice({**view, "status": "applied"}, for_agent=True)
