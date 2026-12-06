"""Delegation guidance for the system prompt (``subagents.delegation_mode``).

Prompt text only: it names the agents ``subagents.allow_agents`` and
``[session_access]`` already let an agent spawn and says how readily to hand
work to them. It never widens or
narrows what the agent may do; ``sessions_spawn`` enforces the allow list.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from agentos.session.keys import normalize_agent_id

_SPAWN_TOOL = "sessions_spawn"

_INTRO = {
    "prefer": (
        "You work with other agents. When a task fits one of them better than you, hand it "
        "over with `sessions_spawn` (set `agent_id`) instead of doing it yourself."
    ),
    "suggest": (
        "Other agents are available to you. For a larger or specialised task, consider "
        "handing it over with `sessions_spawn` (set `agent_id`)."
    ),
}


def _subagent_field(config: Any, agent_id: str, field: str) -> Any:
    """*field* of the agent's ``subagents`` block, else of the global default block."""
    for entry in getattr(config, "agents", None) or []:
        if normalize_agent_id(str(getattr(entry, "id", ""))) == agent_id:
            block = getattr(entry, "subagents", None)
            value = getattr(block, field, None) if block is not None else None
            if value is not None:
                return value
            break
    defaults = getattr(getattr(config, "agents_defaults", None), "subagents", None)
    return getattr(defaults, field, None) if defaults is not None else None


def _pair_allowed(config: Any, caller: str, target: str) -> bool:
    """Whether ``[session_access]`` lets *caller* reach *target* (``sessions_spawn``'s check)."""
    access = getattr(config, "session_access", None)
    if access is None:
        return True
    if getattr(access, "agent_to_agent", True) is False:
        return False
    pairs = getattr(access, "allow_pairs", None) or []
    caller, target = normalize_agent_id(caller), normalize_agent_id(target)

    def side(item: Any) -> str:
        return "*" if str(item).strip() == "*" else normalize_agent_id(str(item))

    return not pairs or any(
        side(source) in ("*", caller) and side(dest) in ("*", target) for source, dest in pairs
    )


def delegation_targets(config: Any, agent_id: str) -> list[str]:
    """Agents *agent_id* may delegate to: ``allow_agents`` limited to enabled entries.

    ``["*"]`` expands to every other enabled configured agent. An unset or empty
    list names none, so there is nothing to advertise. An agent
    ``[session_access]`` keeps the caller from reaching is left out too: it is
    not advertised even though your own turns with the caller are exempt from
    that policy.
    """
    agent_id = normalize_agent_id(agent_id)
    allowed = _subagent_field(config, agent_id, "allow_agents")
    if not allowed:
        return []
    enabled = [
        normalize_agent_id(str(entry.id))
        for entry in getattr(config, "agents", None) or []
        if getattr(entry, "enabled", True)
    ]
    wanted = enabled if "*" in allowed else [normalize_agent_id(str(name)) for name in allowed]
    targets: list[str] = []
    for name in wanted:
        if (
            name != agent_id
            and name in enabled
            and name not in targets
            and _pair_allowed(config, agent_id, name)
        ):
            targets.append(name)
    return targets


def render_delegation_block(config: Any, agent_id: str, tool_names: Iterable[str]) -> str | None:
    """The ``## Delegation`` section for *agent_id*, or ``None`` when it has no mode.

    ``None`` as well for mode ``off``, when ``sessions_spawn`` is not among
    *tool_names*, and when the agent has no one to delegate to.
    """
    normalized = normalize_agent_id(agent_id)
    mode = _subagent_field(config, normalized, "delegation_mode")
    if mode not in _INTRO or _SPAWN_TOOL not in set(tool_names):
        return None
    targets = delegation_targets(config, normalized)
    if not targets:
        return None
    lines = [
        "## Delegation",
        "",
        _INTRO[mode],
        "",
        "Agents you may delegate to:",
        *(f"- `{name}`" for name in targets),
        "",
        "Give each task one clear goal, the inputs it needs and the result you expect, "
        "then check what comes back before you rely on it. Delegating does not change "
        "what needs the user's approval.",
        "",
        "Subagents work alone and report to you. When several need to talk to each other "
        "while they work, spawn each with `peers=true`: they can then list and message one "
        "another and you (`sessions_send`; `mode=\"steer\"` reaches one that is still "
        "working).",
    ]
    return "\n".join(lines)
