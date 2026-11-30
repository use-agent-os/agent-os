"""Doctor findings for ``session_access.allow_pairs`` and agent ``skills`` lists."""

from __future__ import annotations

from types import SimpleNamespace

from agentos.gateway.config import AgentEntryConfig, GatewayConfig, SessionAccessConfig
from agentos.health.agent_access import agent_access_payload, evaluate_agent_access


def _config(**access: object) -> GatewayConfig:
    return GatewayConfig(
        agents=[
            AgentEntryConfig(id="coordinator"),
            AgentEntryConfig(id="researcher", skills=["web-research", "summarize"]),
            AgentEntryConfig(id="writer", skills=[]),
        ],
        session_access=SessionAccessConfig(**access),
    )


def test_defaults_report_nothing() -> None:
    assert evaluate_agent_access(agent_access_payload(GatewayConfig(), [])) == []
    assert evaluate_agent_access(agent_access_payload(None, None)) == []


def test_known_agents_and_wildcards_report_nothing() -> None:
    config = _config(allow_pairs=[["coordinator", "researcher"], ["*", "writer"], ["main", "*"]])
    payload = agent_access_payload(config, ["web-research", "summarize"])
    assert evaluate_agent_access(payload) == []


def test_unknown_agent_in_pairs() -> None:
    config = _config(allow_pairs=[["coordinator", "reseacher"], ["ghost", "writer"]])
    (finding,) = evaluate_agent_access(agent_access_payload(config, None))
    assert finding.id == "session_access.unknown_agent_in_pairs"
    assert finding.severity == "info"
    assert finding.evidence["unknownAgents"] == ["reseacher", "ghost"]
    assert "`reseacher`" in finding.detail and "`ghost`" in finding.detail


def test_unknown_skill_in_an_agent_allowlist() -> None:
    (finding,) = evaluate_agent_access(agent_access_payload(_config(), ["summarize", "other"]))
    assert finding.id == "agents.researcher.unknown_skill"
    assert finding.severity == "info"
    assert finding.evidence == {"agentId": "researcher", "unknownSkills": ["web-research"]}


def test_skill_check_is_skipped_without_a_loader() -> None:
    assert evaluate_agent_access(agent_access_payload(_config(), None)) == []


def test_offline_doctor_reports_the_findings(monkeypatch) -> None:
    from agentos.cli import doctor_cmd

    loader = SimpleNamespace(load_all=lambda: [SimpleNamespace(name="summarize")])
    monkeypatch.setattr(doctor_cmd, "_local_skill_loader", lambda _config: loader)
    findings = doctor_cmd._local_agent_access_findings(_config(allow_pairs=[["x", "writer"]]))
    assert {f.id for f in findings} == {
        "session_access.unknown_agent_in_pairs",
        "agents.researcher.unknown_skill",
    }


def test_rpc_doctor_payload_tolerates_a_missing_loader_and_config() -> None:
    from agentos.gateway.rpc_doctor import _agent_access_payload

    payload = _agent_access_payload(SimpleNamespace(config=None, skill_loader=None))  # type: ignore[arg-type]
    assert payload["installedSkills"] is None
    assert evaluate_agent_access(payload) == []


def test_allowlist_without_the_agentos_skill_is_reported() -> None:
    config = _config()
    findings = evaluate_agent_access(
        agent_access_payload(config, ["agentos", "web-research", "summarize"])
    )
    assert [f.id for f in findings] == [
        "agents.researcher.no_agentos_skill",
        "agents.writer.no_agentos_skill",
    ]
    assert all(f.severity == "info" for f in findings)
    assert "`agentos`" in findings[0].detail
    # Not when the list names it, nor when the skill is not installed at all.
    config.agents[1].skills = ["agentos", "web-research", "summarize"]
    config.agents[2].skills = None
    assert (
        evaluate_agent_access(
            agent_access_payload(config, ["agentos", "web-research", "summarize"])
        )
        == []
    )
    assert (
        evaluate_agent_access(agent_access_payload(_config(), ["web-research", "summarize"])) == []
    )


def test_a_disabled_agents_allowlist_is_still_checked() -> None:
    """Its list still applies when it is spawned, so a typo there still matters."""
    config = GatewayConfig(agents=[AgentEntryConfig(id="off", enabled=False, skills=["typo"])])
    (finding,) = evaluate_agent_access(agent_access_payload(config, ["summarize"]))
    assert finding.id == "agents.off.unknown_skill"


def test_offline_loader_sees_workspace_skills_like_the_gateway(tmp_path) -> None:
    """No false positive for a skill that lives in the workspace skill layer.

    The gateway builds one loader for every agent from these same settings
    (there are no per-agent skill directories), so the offline doctor sees
    what the gateway offers.
    """
    from agentos.cli import doctor_cmd

    workspace = tmp_path / "ws"
    skill_dir = workspace / "skills" / "house-style"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: house-style\ndescription: Use when writing.\n---\n\n# house-style\n",
        encoding="utf-8",
    )
    config = GatewayConfig(
        workspace_dir=str(workspace),
        agents=[AgentEntryConfig(id="writer", skills=["agentos", "house-style"])],
    )
    names = {s.name for s in doctor_cmd._local_skill_loader(config).load_all()}
    assert "house-style" in names
    assert doctor_cmd._local_agent_access_findings(config) == []
