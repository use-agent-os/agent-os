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
