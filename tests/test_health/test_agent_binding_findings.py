"""``agentos doctor`` findings for routing bindings and channel ``agent_id``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agentos.gateway.bindings import RouteFacts, binding_doctor_rows, resolve_binding
from agentos.gateway.config import (
    AgentBinding,
    AgentEntryConfig,
    BindingMatch,
    ChannelsConfig,
    GatewayConfig,
)
from agentos.health import evaluator


def agent_binding_findings(config: GatewayConfig) -> list[Any]:
    return evaluator.agent_binding_findings(**binding_doctor_rows(config))


def _b(agent: str, **match: Any) -> AgentBinding:
    return AgentBinding(agent_id=agent, match=BindingMatch(**match))


def _config(
    *,
    agents: list[AgentEntryConfig] | None = None,
    bindings: list[AgentBinding] | None = None,
    channels: list[dict[str, Any]] | None = None,
) -> GatewayConfig:
    return GatewayConfig(
        agents=agents or [],
        bindings=bindings or [],
        channels=ChannelsConfig.model_validate(
            {"channels": channels if channels is not None else [TELEGRAM]}
        ),
    )


TELEGRAM = {"name": "personal", "type": "telegram", "token": "t", "agent_id": "ops"}
SLACK = {"name": "work", "type": "slack", "token": "t"}


def _by_id(config: GatewayConfig) -> dict[str, Any]:
    return {f.id: f for f in agent_binding_findings(config)}


def test_clean_config_has_no_findings() -> None:
    cfg = _config(
        agents=[AgentEntryConfig(id="ops"), AgentEntryConfig(id="support")],
        bindings=[_b("support", channel="telegram", account="personal", peer_kind="group")],
    )
    assert agent_binding_findings(cfg) == []


def test_no_agents_no_bindings_has_no_findings() -> None:
    assert agent_binding_findings(GatewayConfig()) == []


def test_unknown_agent_from_binding_and_entry() -> None:
    cfg = _config(bindings=[_b("ghost", channel="telegram")])
    finding = _by_id(cfg)["agents.binding.unknown_agent"]
    assert finding.severity == "warn"
    assert finding.evidence["agentIds"] == ["ghost", "ops"]
    assert finding.evidence["channels"] == ["personal"]
    commands = [step.command for step in finding.fix_steps]
    assert "agentos agents add ghost" in commands
    assert "agentos agents unbind --agent ghost --channel telegram" in commands
    assert "agentos channels edit personal --field agent_id=main" in commands


def test_disabled_agent() -> None:
    cfg = _config(
        agents=[AgentEntryConfig(id="ops"), AgentEntryConfig(id="off", enabled=False)],
        bindings=[_b("off", channel="telegram", peer_kind="direct", peer_id="7")],
    )
    finding = _by_id(cfg)["agents.binding.disabled_agent"]
    assert finding.evidence["agentIds"] == ["off"]
    assert finding.fix_steps[0].command == (
        "agentos agents unbind --agent off --channel telegram --peer-kind direct --peer 7"
    )


def test_unknown_channel_type_or_account() -> None:
    cfg = _config(
        agents=[AgentEntryConfig(id="ops")],
        bindings=[
            _b("ops", channel="telegrm"),
            _b("ops", channel="telegram", account="nope"),
            _b("ops", channel="telegram", account="personal"),
        ],
    )
    finding = _by_id(cfg)["agents.binding.unknown_channel"]
    assert [b["index"] for b in finding.evidence["bindings"]] == [0, 1]


def test_shadowed_rule_is_info() -> None:
    cfg = _config(
        agents=[AgentEntryConfig(id="ops"), AgentEntryConfig(id="b")],
        bindings=[
            _b("ops", channel="telegram", account="personal"),
            _b("b", channel="telegram", account="personal"),
        ],
    )
    finding = _by_id(cfg)["agents.binding.shadowed"]
    assert finding.severity == "info"
    assert finding.evidence["shadowed"][0]["shadowedBy"] == 0
    assert finding.evidence["shadowed"][0]["binding"]["agentId"] == "b"


def test_unbound_default_only_with_several_agents() -> None:
    channels = [TELEGRAM, SLACK]
    single = _config(channels=[SLACK])
    assert "agents.channel.unbound_default" not in _by_id(single)

    cfg = _config(agents=[AgentEntryConfig(id="ops")], channels=channels)
    finding = _by_id(cfg)["agents.channel.unbound_default"]
    assert finding.severity == "info"
    assert finding.evidence["channels"] == ["work"]
    # One runnable step per enabled agent, no placeholder to fill in.
    assert [step.command for step in finding.fix_steps] == [
        "agentos agents bind --agent ops --channel slack --account work"
    ]
    assert all("AGENT_ID" not in (step.command or "") for step in finding.fix_steps)

    covered = _config(
        agents=[AgentEntryConfig(id="ops")],
        channels=channels,
        bindings=[_b("ops", channel="slack", team_id="T1")],
    )
    assert "agents.channel.unbound_default" not in _by_id(covered)


def test_local_doctor_reports_binding_findings(tmp_path: Path) -> None:
    from agentos.cli.doctor_cmd import _local_config_findings
    from agentos.onboarding.config_store import persist_config

    cfg = _config(bindings=[_b("ghost", channel="telegram")])
    target = tmp_path / "c.toml"
    persist_config(cfg, path=target)
    ids = {f.id for f in _local_config_findings(target)}
    assert "agents.binding.unknown_agent" in ids


@pytest.mark.asyncio
async def test_doctor_status_rpc_reports_binding_findings() -> None:
    from agentos.gateway.rpc import RpcContext
    from agentos.gateway.rpc_doctor import _agent_binding_findings

    cfg = _config(bindings=[_b("ghost", channel="telegram")])
    ids = {f.id for f in _agent_binding_findings(RpcContext(conn_id="t", config=cfg))}
    assert ids == {"agents.binding.unknown_agent"}


def test_shadowed_fix_step_removes_only_the_duplicate_by_index(tmp_path: Path) -> None:
    """Two identical rules: the fix step must leave the winning one in place."""
    import asyncio

    from agentos.agents.registry import AgentRegistry

    cfg = _config(
        agents=[AgentEntryConfig(id="ops")],
        bindings=[
            _b("ops", channel="telegram", account="personal"),
            _b("ops", channel="telegram", peer_kind="group"),
            _b("ops", channel="telegram", peer_kind="group"),
            _b("ops", channel="telegram", peer_kind="group"),
        ],
    )
    finding = _by_id(cfg)["agents.binding.shadowed"]
    commands = [step.command for step in finding.fix_steps]
    # Highest index first, so running them in order never renumbers the next one.
    assert commands == [
        "agentos agents unbind --index 3 --agent ops --channel telegram --peer-kind group",
        "agentos agents unbind --index 2 --agent ops --channel telegram --peer-kind group",
    ]
    registry = AgentRegistry(cfg, persist_changes=False)
    for index in (3, 2):
        asyncio.run(
            registry.remove_binding_at(
                index, agent_id="ops", match={"channel": "telegram", "peer_kind": "group"}
            )
        )
    assert [b.match.peer_kind for b in cfg.bindings] == [None, "group"]
    assert "agents.binding.shadowed" not in _by_id(cfg)


def test_unknown_and_disabled_details_say_bindings_fall_back() -> None:
    cfg = _config(
        agents=[AgentEntryConfig(id="ops"), AgentEntryConfig(id="off", enabled=False)],
        bindings=[_b("ghost", channel="telegram"), _b("off", channel="telegram", account="x")],
    )
    found = _by_id(cfg)
    for finding_id in ("agents.binding.unknown_agent", "agents.binding.disabled_agent"):
        assert "stay with the channel entry's agent_id" in found[finding_id].detail


def test_doctor_status_says_restart_pending_when_running_set_differs() -> None:
    from types import SimpleNamespace

    from agentos.gateway.rpc import RpcContext
    from agentos.gateway.rpc_doctor import _agent_binding_findings

    cfg = _config(
        agents=[AgentEntryConfig(id="ops")],
        bindings=[_b("ops", channel="telegram", account="personal")],
    )
    running = SimpleNamespace(running_bindings=tuple(cfg.bindings))
    ctx = RpcContext(conn_id="t", config=cfg, channel_manager=running)
    assert {f.id for f in _agent_binding_findings(ctx)} == set()

    # An RPC add lands in config; the gateway still routes with the old set.
    cfg.bindings.append(_b("ops", channel="telegram", peer_kind="group"))
    pending = {f.id: f for f in _agent_binding_findings(ctx)}
    assert set(pending) == {"agents.binding.restart_pending"}
    assert pending["agents.binding.restart_pending"].fix_steps[0].command == (
        "agentos gateway restart"
    )
    # No running manager (local doctor): nothing to compare with.
    assert binding_doctor_rows(cfg)["pending"] is False


def test_restart_pending_ignores_changes_routing_does_not_see() -> None:
    """Rules moved past another tier, or a new comment, route as before."""
    peer = _b("ops", channel="telegram", peer_kind="group", peer_id="-100")
    account = _b("main", channel="telegram", account="personal")
    group = _b("ops", channel="telegram", peer_kind="group")
    # Two rules for the same chat: the first in config wins.
    same_chat = _b("main", channel="telegram", peer_kind="group", peer_id="-100")
    running = [peer, same_chat, account, group]

    def pending(bindings: list[AgentBinding]) -> bool:
        cfg = _config(agents=[AgentEntryConfig(id="ops")], bindings=bindings)
        return bool(binding_doctor_rows(cfg, running=running)["pending"])

    assert pending([account, group, peer, same_chat]) is False
    commented = peer.model_copy(update={"comment": "the ops group"})
    assert pending([commented, same_chat, account, group]) is False
    # Order inside a tier decides which of two matching rules wins.
    assert pending([same_chat, peer, account, group]) is True
    # A removed rule, or one routed to another agent.
    assert pending([peer, same_chat, account]) is True
    rerouted = group.model_copy(update={"agent_id": "main"})
    assert pending([peer, same_chat, account, rerouted]) is True


# One rule per tier, two that overlap in every tier, on one Discord guild.
_TIER_RULES = [
    _b("a", channel="discord", peer_kind="group", peer_id="thread-1"),
    _b("b", channel="discord", peer_kind="group", peer_id="thread-1", account="work"),
    _b("p", channel="discord", peer_kind="group", peer_id="parent-1"),
    _b("c", channel="discord", peer_kind="group"),
    _b("d", channel="discord", peer_kind="group", account="work"),
    _b("e", channel="discord", guild_id="g1"),
    _b("f", channel="discord", guild_id="g1", account="work"),
    _b("g", channel="discord", team_id="t1"),
    _b("h", channel="discord", team_id="t1", account="work"),
    _b("i", channel="discord", account="work"),
    _b("k", channel="discord"),
]
_TIER_FACTS = [
    RouteFacts(channel="discord", account=account, peer_kind=kind, peer_id=peer, **extra)
    for account in ("work", "home")
    for kind in ("group", "direct")
    for peer, extra in (
        ("thread-1", {"parent_peer_id": "parent-1", "guild_id": "g1", "team_id": "t1"}),
        ("parent-1", {"guild_id": "g1"}),
        ("other", {"team_id": "t1"}),
        ("other", {}),
    )
]


def _routes(bindings: list[AgentBinding]) -> list[str | None]:
    hits = (resolve_binding(bindings, facts) for facts in _TIER_FACTS)
    return [hit[1].agent_id if hit is not None else None for hit in hits]


def test_restart_pending_never_misses_a_routing_change_and_flags_every_tier_swap() -> None:
    """Both directions, against what routing does for messages that hit every tier.

    Not pending must mean every message routes as before; swapping two rules
    of one tier that compete for a message is pending, and swapping two that
    cannot is not.
    """
    import random

    rules = _TIER_RULES
    rng = random.Random(4132)
    unchanged = 0
    for _ in range(300):
        changed = rules[:]
        rng.shuffle(changed)
        if rng.random() < 0.3:
            index = rng.randrange(len(changed))
            changed[index] = changed[index].model_copy(update={"agent_id": "z"})
        if rng.random() < 0.2:
            del changed[rng.randrange(len(changed))]
        cfg = _config(bindings=changed)
        if not binding_doctor_rows(cfg, running=rules)["pending"]:
            unchanged += 1
            assert _routes(changed) == _routes(rules), changed
    # Cross-tier moves happened and were found to route the same.
    assert unchanged > 0
    # The catch-all channel rule written first still is tried last.
    moved = [rules[-1], *rules[:-1]]
    assert binding_doctor_rows(_config(bindings=moved), running=rules)["pending"] is False
    assert _routes(moved) == _routes(rules)

    pairs = {"peer": (0, 1), "peer_kind": (3, 4), "guild": (5, 6), "team": (7, 8)}
    for tier, (first, second) in pairs.items():
        swapped = rules[:]
        swapped[first], swapped[second] = swapped[second], swapped[first]
        cfg = _config(bindings=swapped)
        assert binding_doctor_rows(cfg, running=rules)["pending"] is True, tier
        assert _routes(swapped) != _routes(rules), tier
    # A thread's rule and its parent's never compete; nor do two other chats.
    parent_first = [rules[2], rules[0], rules[1], *rules[3:]]
    assert binding_doctor_rows(_config(bindings=parent_first), running=rules)["pending"] is False
    other_chat = _b("q", channel="discord", peer_kind="group", peer_id="other")
    assert (
        binding_doctor_rows(_config(bindings=[other_chat, *rules]), running=[*rules, other_chat])[
            "pending"
        ]
        is False
    )
    # The same rules for one chat, both to one agent: order picks no other agent.
    twin = rules[1].model_copy(update={"agent_id": "a"})
    alike = [rules[0], twin, *rules[2:]]
    assert (
        binding_doctor_rows(_config(bindings=[twin, rules[0], *rules[2:]]), running=alike)[
            "pending"
        ]
        is False
    )


def test_human_doctor_output_keeps_toml_table_names(capsys: pytest.CaptureFixture[str]) -> None:
    """``[[agents]]`` in a finding's text is not swallowed as Rich markup."""
    from agentos.cli.doctor_cmd import _render_report

    finding = _by_id(_config(bindings=[_b("ghost", channel="telegram")]))[
        "agents.binding.unknown_agent"
    ]
    _render_report({"summary": "s", "findings": [finding.to_dict()]})
    out = " ".join(capsys.readouterr().out.split())
    assert "[[agents]]" in out
