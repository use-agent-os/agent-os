"""``agentos doctor`` findings for routing bindings and channel ``agent_id``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from agentos.gateway.bindings import binding_doctor_rows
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
    assert finding.fix_steps[0].command == (
        "agentos agents bind --agent AGENT_ID --channel slack --account work"
    )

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
