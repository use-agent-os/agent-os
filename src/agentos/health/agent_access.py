"""Doctor findings for ``[session_access]`` and per-agent ``skills`` lists.

Both settings name things by id -- agents in ``allow_pairs``, skills in an
agent entry's ``skills`` -- and a typo there fails quietly: a pair that never
matches refuses the delegation it was meant to allow, and a skill name that
matches nothing leaves the agent without it. These findings point at the name.
"""

from __future__ import annotations

from typing import Any

from agentos.health.model import FixStep, HealthFinding

#: The bundled skill that documents AgentOS's own CLI and config.
_OPERATOR_SKILL = "agentos"


def agent_access_payload(config: Any, skill_names: list[str] | None) -> dict[str, Any]:
    """What :func:`evaluate_agent_access` reads, from a gateway config.

    ``skill_names`` is every installed skill, or ``None`` when no loader was
    available (the unknown-skill check is skipped then, not guessed).
    """
    # Entry ids and pair ids are normalized when the config is validated.
    agents = ["main"]
    agent_skills: dict[str, list[str]] = {}
    for entry in getattr(config, "agents", None) or []:
        agent_id = str(getattr(entry, "id", "") or "")
        agents.append(agent_id)
        skills = getattr(entry, "skills", None)
        if isinstance(skills, list):
            agent_skills[agent_id] = [str(name) for name in skills]
    access = getattr(config, "session_access", None)
    pairs = getattr(access, "allow_pairs", None) or []
    return {
        "agents": agents,
        "allowPairs": [list(pair) for pair in pairs],
        "agentSkills": agent_skills,
        "installedSkills": sorted(skill_names) if skill_names is not None else None,
    }


def evaluate_agent_access(payload: dict[str, Any]) -> list[HealthFinding]:
    findings: list[HealthFinding] = []
    known_agents = set(payload.get("agents") or ["main"])
    unknown_agents: list[str] = []
    for pair in payload.get("allowPairs") or []:
        for agent_id in pair:
            if agent_id != "*" and agent_id not in known_agents and agent_id not in unknown_agents:
                unknown_agents.append(agent_id)
    if unknown_agents:
        names = ", ".join(f"`{name}`" for name in unknown_agents)
        findings.append(
            HealthFinding(
                id="session_access.unknown_agent_in_pairs",
                severity="info",
                surface="agents",
                title="session_access.allow_pairs names agents that do not exist",
                detail=(
                    f"{names} {'is' if len(unknown_agents) == 1 else 'are'} not a configured "
                    "agent, so the pairs naming them never match and cross-agent spawn and "
                    "send between those agents are refused. Fix the id or add the agent. "
                    "See docs/sessions.md#session-access."
                ),
                evidence={"unknownAgents": unknown_agents, "agents": sorted(known_agents)},
                fix_steps=[
                    FixStep(label="List agents", command="agentos agents list"),
                    FixStep(
                        label="Review the pairs",
                        command="agentos config get session_access.allow_pairs",
                    ),
                ],
                restart_required=True,
            )
        )

    installed = payload.get("installedSkills")
    # Only when the skill is installed to be offered; skipped without a loader.
    operator_skill_installed = installed is not None and _OPERATOR_SKILL in installed
    for agent_id, skills in sorted((payload.get("agentSkills") or {}).items()):
        if _OPERATOR_SKILL in skills or not operator_skill_installed:
            continue
        findings.append(
            HealthFinding(
                id=f"agents.{agent_id}.no_agentos_skill",
                severity="info",
                surface="agents",
                title=f"Agent {agent_id} is not offered the agentos skill",
                detail=(
                    f"The skills list of agent `{agent_id}` does not name `{_OPERATOR_SKILL}`, "
                    "the bundled guide to AgentOS's own CLI and config, so the agent cannot "
                    "look up how to operate AgentOS. Add it to the list if the agent should. "
                    "See docs/agents.md#per-agent-skills."
                ),
                evidence={"agentId": agent_id, "skills": list(skills)},
                fix_steps=[
                    FixStep(label="Review the agent's skills", command="agentos agents list --json")
                ],
                restart_required=True,
            )
        )
    if installed is None:
        return findings
    installed_set = set(installed)
    for agent_id, skills in sorted((payload.get("agentSkills") or {}).items()):
        missing = [name for name in skills if name not in installed_set]
        if not missing:
            continue
        names = ", ".join(f"`{name}`" for name in missing)
        findings.append(
            HealthFinding(
                id=f"agents.{agent_id}.unknown_skill",
                severity="info",
                surface="agents",
                title=f"Agent {agent_id} lists skills that are not installed",
                detail=(
                    f"The skills list of agent `{agent_id}` names {names}, which no installed "
                    "skill matches, so the agent is not offered "
                    f"{'it' if len(missing) == 1 else 'them'}. Fix the name or install the "
                    "skill. See docs/agents.md#per-agent-skills."
                ),
                evidence={"agentId": agent_id, "unknownSkills": missing},
                fix_steps=[FixStep(label="List installed skills", command="agentos skills list")],
                restart_required=True,
            )
        )
    return findings
