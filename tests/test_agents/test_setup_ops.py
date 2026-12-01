"""Typed setup operations: the closed schema, the diff, the risk notes and the apply path."""

from __future__ import annotations

from pathlib import Path

import pytest

from agentos.agents import roles as agent_roles
from agentos.agents.registry import AgentRegistry
from agentos.agents.setup_ops import (
    Requester,
    SetupOperationError,
    apply_operations,
    assess_risks,
    config_changes,
    parse_operations,
    rollback_seeded,
)
from agentos.agents.setup_schema import MAX_TEAM_ROLES, OPERATION_NAMES, ROLE_NAMES
from agentos.gateway.config import GatewayConfig

MAIN = Requester(agent_id="main", session_key="agent:main:chat", caller_kind="agent")


def _ids(ops: list[dict]) -> list[str]:
    return [op["op"] for op in ops]


# ── Schema: each op parses to its normalized form ────────────────────────────


def test_every_operation_parses_in_normalized_form() -> None:
    ops = parse_operations(
        [
            {"op": "agent.create", "agent_id": "research", "role": "researcher", "name": " R "},
            {"op": "team.create", "prefix": "editorial", "coordinator": "chief"},
            {
                "op": "binding.add",
                "agent_id": "ops",
                "match": {"channel": "Telegram", "peer_kind": "group", "peer_id": -100123},
                "comment": "ops room",
            },
            {"op": "binding.remove", "agent_id": "main", "match": {"channel": "telegram"}},
            {
                "op": "agent.set",
                "agent_id": "ops",
                "skills": ["notes", " notes ", "tasks"],
                "delegation_mode": "prefer",
                "allow_agents": ["Research", "*"],
            },
            {"op": "session_access.set", "visibility": "tree", "agent_to_agent": False},
        ]
    )

    assert _ids(ops) == [
        "agent.create",
        "team.create",
        "binding.add",
        "binding.remove",
        "agent.set",
        "session_access.set",
    ]
    assert ops[0] == {
        "op": "agent.create",
        "agent_id": "research",
        "name": "R",
        "role": "researcher",
    }
    assert ops[2]["match"] == {"channel": "telegram", "peer_kind": "group", "peer_id": "-100123"}
    assert ops[4]["skills"] == ["notes", "tasks"]
    assert ops[4]["allow_agents"] == ["research", "*"]


def test_operation_names_and_roles_match_the_registry_and_role_templates() -> None:
    assert ROLE_NAMES == agent_roles.ROLE_NAMES
    assert MAX_TEAM_ROLES == agent_roles.MAX_TEAM_ROLES
    assert "agent.create" in OPERATION_NAMES and len(OPERATION_NAMES) == 7


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"op": "config.set", "path": "tools"}, "unknown op"),
        ({"op": "agent.create", "agent_id": "a", "tools": {"allow": ["x"]}}, "unsupported field"),
        (
            {
                "op": "binding.add",
                "agent_id": "ops",
                "match": {"channel": "telegram"},
                "force": True,
            },
            "unsupported field",
        ),
        ({"op": "agent.create", "agent_id": "main"}, "agent"),
        ({"op": "agent.create", "agent_id": "Bad Id"}, "agent"),
        ({"op": "agent.create", "agent_id": "con"}, "reserved"),
        ({"op": "agent.create", "agent_id": "a", "role": "wizard"}, "unknown role"),
        ({"op": "team.create", "prefix": "Bad Prefix"}, "agent id"),
        ({"op": "binding.add", "agent_id": "ops", "match": {}}, "channel"),
        (
            {
                "op": "binding.add",
                "agent_id": "ops",
                "match": {"channel": "telegram", "guild": "x"},
            },
            "unsupported",
        ),
        (
            {
                "op": "binding.add",
                "agent_id": "ops",
                "match": {"channel": "telegram", "peer_id": "1"},
            },
            "peer_kind",
        ),
        ({"op": "binding.remove", "match": "telegram"}, "match must be an object"),
        ({"op": "agent.set", "agent_id": "ops"}, "at least one field"),
        ({"op": "agent.set", "agent_id": "ops", "delegation_mode": "always"}, "delegation_mode"),
        ({"op": "agent.set", "agent_id": "ops", "skills": "notes"}, "list of strings"),
        ({"op": "session_access.set"}, "at least one field"),
        ({"op": "session_access.set", "visibility": "world"}, "visibility"),
        ({"op": "session_access.set", "allow_pairs": [["a"]]}, "allow_pairs"),
    ],
)
def test_the_schema_refuses_what_it_does_not_name(change: dict, message: str) -> None:
    with pytest.raises(SetupOperationError, match=message):
        parse_operations([change])


def test_bulk_size_and_shape_are_enforced() -> None:
    with pytest.raises(SetupOperationError, match="non-empty"):
        parse_operations([])
    with pytest.raises(SetupOperationError, match="at most 10"):
        parse_operations([{"op": "session_access.set", "visibility": "all"}] * 11)
    with pytest.raises(SetupOperationError, match="must be an object"):
        parse_operations(["agent.create"])


def test_a_bulk_team_and_route_is_one_list_of_changes() -> None:
    ops = parse_operations(
        [
            {"op": "team.create", "prefix": "research"},
            {
                "op": "binding.add",
                "agent_id": "research-coordinator",
                "match": {"channel": "telegram", "peer_kind": "group", "peer_id": "-100"},
            },
        ]
    )
    assert len(ops) == 2


# ── Diff and risk notes ──────────────────────────────────────────────────────


async def test_the_diff_lists_exact_field_changes_and_keys_bindings_by_match() -> None:
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)
    await registry.create_agent(agent_id="ops", model="a")
    await registry.add_binding(
        agent_id="main", match={"channel": "telegram", "peer_kind": "group", "peer_id": "-1"}
    )
    before = cfg.model_copy(deep=True)

    await registry.update_agent("ops", model="b")
    await registry.remove_bindings(
        match={"channel": "telegram", "peer_kind": "group", "peer_id": "-1"}
    )
    await registry.set_session_access({"visibility": "self"})

    rows = {row["path"]: row for row in config_changes(before, cfg)}
    assert rows["agents.ops.model"] == {"path": "agents.ops.model", "before": "a", "after": "b"}
    assert rows["bindings.telegram group=-1"] == {
        "path": "bindings.telegram group=-1",
        "before": {
            "agent_id": "main",
            "match": {"channel": "telegram", "peer_kind": "group", "peer_id": "-1"},
        },
        "after": None,
    }
    assert rows["session_access.visibility"] == {
        "path": "session_access.visibility",
        "before": "all",
        "after": "self",
    }


async def test_a_move_is_called_a_move_and_names_both_agents() -> None:
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)
    await registry.create_agent(agent_id="ops")
    match = {"channel": "telegram", "peer_kind": "group", "peer_id": "-100"}
    await registry.add_binding(agent_id="main", match=match)
    ops = parse_operations(
        [
            {"op": "binding.remove", "match": match},
            {"op": "binding.add", "agent_id": "ops", "match": match},
        ]
    )

    risks = assess_risks(cfg, ops, requester=MAIN, after=cfg)

    assert "moves telegram group=-100 from main to ops" in risks


async def test_self_modification_and_widening_access_are_flagged() -> None:
    cfg = GatewayConfig()
    cfg.session_access.visibility = "agent"
    cfg.session_access.agent_to_agent = False
    registry = AgentRegistry(cfg, persist_changes=False)
    await registry.create_agent(agent_id="ops", skills=["notes"])
    ops = parse_operations(
        [
            {"op": "agent.set", "agent_id": "ops", "allow_agents": ["*"], "skills": None},
            {"op": "session_access.set", "visibility": "all", "agent_to_agent": True},
        ]
    )
    # The preview copy, as the service builds it: the ops applied to a copy of the config.
    after = cfg.model_copy(deep=True)
    await apply_operations(
        AgentRegistry(after, persist_changes=False),
        ops,
        requester=Requester("ops", None, "agent"),
        seeded=[],
        dry_run=True,
    )

    risks = assess_risks(cfg, ops, requester=Requester("ops", None, "agent"), after=after)

    assert "changes the requesting agent's own definition (ops)" in risks
    assert "lets ops hand work to any agent" in risks
    assert "widens the skills ops is offered" in risks
    assert "widens session access: visibility agent -> all" in risks
    assert "lets agents reach sessions of other agents" in risks


async def test_a_change_to_another_agent_is_not_self_modification() -> None:
    cfg = GatewayConfig()
    await AgentRegistry(cfg, persist_changes=False).create_agent(agent_id="ops")
    ops = parse_operations([{"op": "agent.set", "agent_id": "ops", "model": "x"}])
    after = cfg.model_copy(deep=True)
    await apply_operations(
        AgentRegistry(after, persist_changes=False), ops, requester=MAIN, seeded=[], dry_run=True
    )

    risks = assess_risks(cfg, ops, requester=MAIN, after=after)

    assert risks == ["changes ops's model to x (cost)"]


def test_narrowing_access_is_not_a_risk() -> None:
    cfg = GatewayConfig()
    cfg.session_access.visibility = "agent"
    after = cfg.model_copy(deep=True)
    after.session_access.visibility = "self"
    ops = parse_operations([{"op": "session_access.set", "visibility": "self"}])

    assert assess_risks(cfg, ops, requester=MAIN, after=after) == []


# ── Apply path ───────────────────────────────────────────────────────────────


async def test_a_team_is_created_with_agent_proposal_provenance(tmp_path: Path) -> None:
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)
    ops = parse_operations([{"op": "team.create", "prefix": "editorial"}])
    seeded: list[agent_roles.RoleApplication] = []

    async with registry.batch():
        done = await apply_operations(
            registry, ops, requester=MAIN, seeded=seeded, workspace_root=tmp_path
        )

    assert done[0]["agentIds"] == [
        "editorial-coordinator",
        "editorial-researcher",
        "editorial-writer",
        "editorial-reviewer",
    ]
    coordinator = registry.agent_entry("editorial-coordinator")
    assert coordinator is not None
    assert coordinator.created_via == "agent_proposal"
    assert coordinator.created_by == "main"
    assert coordinator.subagents is not None
    assert coordinator.subagents.delegation_mode == "prefer"
    assert (tmp_path / "editorial-researcher" / "AGENTS.md").exists()


async def test_rollback_seeded_removes_the_workspaces_a_failed_apply_wrote(tmp_path: Path) -> None:
    registry = AgentRegistry(GatewayConfig(), persist_changes=False)
    ops = parse_operations([{"op": "team.create", "prefix": "temp"}])
    seeded: list[agent_roles.RoleApplication] = []
    await apply_operations(registry, ops, requester=MAIN, seeded=seeded, workspace_root=tmp_path)
    assert (tmp_path / "temp-writer").exists()

    rollback_seeded(seeded)

    assert not (tmp_path / "temp-writer" / "AGENTS.md").exists()


async def test_an_op_naming_an_unknown_agent_is_refused_with_its_position() -> None:
    registry = AgentRegistry(GatewayConfig(), persist_changes=False)
    ops = parse_operations(
        [
            {"op": "session_access.set", "visibility": "all"},
            {"op": "binding.add", "agent_id": "ghost", "match": {"channel": "telegram"}},
        ]
    )

    with pytest.raises(SetupOperationError, match=r"change 2 \(binding.add\)"):
        async with registry.batch():
            await apply_operations(registry, ops, requester=MAIN, seeded=[])


async def test_clearing_an_allow_list_is_a_widening() -> None:
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)
    await registry.create_agent(agent_id="ops")
    await registry.update_agent("ops", subagents={"allow_agents": ["research"]})
    ops = parse_operations([{"op": "agent.set", "agent_id": "ops", "allow_agents": None}])
    after = cfg.model_copy(deep=True)
    await apply_operations(
        AgentRegistry(after, persist_changes=False), ops, requester=MAIN, seeded=[], dry_run=True
    )

    risks = assess_risks(cfg, ops, requester=MAIN, after=after)

    assert "lets ops hand work to any agent (allow_agents cleared)" in risks


async def test_pair_lists_are_judged_by_the_pairs_they_allow() -> None:
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)
    await registry.create_agent(agent_id="ops")
    await registry.create_agent(agent_id="research")

    def risks_of(old_pairs: list[list[str]], new_pairs: list[list[str]]) -> list[str]:
        before = cfg.model_copy(deep=True)
        before.session_access.allow_pairs = old_pairs
        ops = parse_operations([{"op": "session_access.set", "allow_pairs": new_pairs}])
        after = before.model_copy(deep=True)
        after.session_access.allow_pairs = new_pairs
        return assess_risks(before, ops, requester=MAIN, after=after)

    # Empty means every pair: naming one pair narrows, so it is not a risk.
    assert risks_of([], [["ops", "research"]]) == []
    # Swapping the pair reaches a pair the old list did not allow: a widening.
    assert "widens which agent pairs may reach each other" in risks_of(
        [["ops", "research"]], [["research", "ops"]]
    )
    # A wildcard source reaches every agent for that destination.
    assert "widens which agent pairs may reach each other" in risks_of(
        [["ops", "research"]], [["*", "research"]]
    )
    # The same list, written again, is nothing new.
    assert risks_of([["ops", "research"]], [["ops", "research"]]) == []


async def test_a_route_without_a_chat_says_it_takes_every_message() -> None:
    cfg = GatewayConfig()
    await AgentRegistry(cfg, persist_changes=False).create_agent(agent_id="ops")
    ops = parse_operations(
        [{"op": "binding.add", "agent_id": "ops", "match": {"channel": "telegram"}}]
    )

    risks = assess_risks(cfg, ops, requester=MAIN, after=cfg)

    assert any("every message on the channel" in note for note in risks)


async def test_a_move_keeps_only_the_move_note() -> None:
    cfg = GatewayConfig()
    registry = AgentRegistry(cfg, persist_changes=False)
    await registry.create_agent(agent_id="ops")
    match = {"channel": "telegram", "peer_kind": "group", "peer_id": "-100"}
    await registry.add_binding(agent_id="main", match=match)
    ops = parse_operations(
        [
            {"op": "binding.remove", "match": match},
            {"op": "binding.add", "agent_id": "ops", "match": match},
        ]
    )

    assert assess_risks(cfg, ops, requester=MAIN, after=cfg) == [
        "moves telegram group=-100 from main to ops"
    ]


def test_a_free_text_field_holding_a_credential_is_refused_by_name() -> None:
    # Built from parts so this file holds no credential-shaped literal.
    key = "sk" + "-proj-abcdefghijklmnopqrstuvwx"
    with pytest.raises(SetupOperationError, match="description looks like it holds a secret"):
        parse_operations(
            [
                {
                    "op": "agent.create",
                    "agent_id": "research",
                    "description": f"use {key} for the calls",
                }
            ]
        )
