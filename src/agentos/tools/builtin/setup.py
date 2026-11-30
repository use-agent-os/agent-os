"""The ``propose_setup`` tool: an agent asks for setup changes, the operator decides.

The tool files one proposal and returns at once. It never writes config: the
operator approves or denies it, and the outcome comes back to this session as
a notice. The service is injected by gateway boot (like ``agents_list``), so
this module does not import the gateway.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from agentos.agents.setup_schema import (
    DELEGATION_MODES,
    OPERATION_NAMES,
    ROLE_NAMES,
    SESSION_VISIBILITIES,
)
from agentos.tools.registry import tool
from agentos.tools.types import ToolError, current_tool_context

_service: Any = None


def set_setup_proposals(service: Any | None) -> None:
    """Install the proposal service (gateway boot); ``None`` turns the tool off."""
    global _service
    _service = service


_MATCH_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "Which messages the route applies to. channel is required.",
    "properties": {
        "channel": {"type": "string", "description": "telegram, slack, discord, ..."},
        "account": {"type": "string", "description": "the channel account name"},
        "peer_kind": {"type": "string", "enum": ["direct", "group"]},
        "peer_id": {"type": "string", "description": "the chat (group) or sender (direct)"},
        "guild_id": {"type": "string"},
        "team_id": {"type": "string", "description": "Slack workspace id"},
    },
    "additionalProperties": False,
}

_CHANGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "One typed change. Only the fields of its op are accepted.",
    "properties": {
        "op": {"type": "string", "enum": list(OPERATION_NAMES)},
        "agent_id": {"type": "string", "description": "lowercase id, e.g. research"},
        "name": {"type": "string"},
        "description": {"type": "string"},
        "model": {"type": ["string", "null"]},
        "role": {"type": "string", "enum": list(ROLE_NAMES)},
        "prefix": {"type": "string", "description": "team ids become <prefix>-<role>"},
        "coordinator": {"type": "string", "description": "id of the team's coordinator"},
        "match": _MATCH_SCHEMA,
        "comment": {"type": "string"},
        "skills": {"type": ["array", "null"], "items": {"type": "string"}},
        "delegation_mode": {"type": ["string", "null"], "enum": [*DELEGATION_MODES, None]},
        "allow_agents": {"type": ["array", "null"], "items": {"type": "string"}},
        "visibility": {"type": "string", "enum": list(SESSION_VISIBILITIES)},
        "agent_to_agent": {"type": "boolean"},
        "allow_pairs": {
            "type": "array",
            "items": {"type": "array", "items": {"type": "string"}, "minItems": 2, "maxItems": 2},
        },
    },
    "required": ["op"],
    "additionalProperties": False,
}


@tool(
    name="propose_setup",
    description=(
        "Ask the operator to set up agents, teams or routing. Files one proposal for the "
        "operator to approve in AgentOS; nothing changes until they approve it. Use one call "
        "for the whole plan (a team plus the chat routes to it). Ops: agent.create (optional "
        "role), team.create (prefix, coordinator), binding.add / binding.remove (route a chat "
        "to an agent), agent.set (skills, model, delegation_mode, allow_agents), "
        "session_access.set (visibility, agent_to_agent, allow_pairs). Ask the user first for "
        "anything missing: which chat, which team, which agent. After the call, tell the user "
        "the proposal id, what it changes and where to approve it (the reply says where); never "
        "say it is done, and never ask them to reply yes to you: that approves nothing."
    ),
    params={
        "summary": {
            "type": "string",
            "description": "One sentence the operator reads on the approval card.",
        },
        "changes": {
            "type": "array",
            "minItems": 1,
            "maxItems": 10,
            "items": _CHANGE_SCHEMA,
            "description": "The typed changes, applied together or not at all.",
        },
    },
    required=["summary", "changes"],
    # One tool_search away: it costs no schema in ordinary requests.
    defer_loading=True,
)
async def propose_setup(summary: str, changes: list[dict[str, Any]]) -> str:
    service = _service
    if service is None:
        raise ToolError("Setup proposals are not available in this gateway")
    ctx = current_tool_context.get()
    if ctx is None:
        # Fail closed: a filing with no caller would be booked to main, and main
        # is the agent the operator trusts most.
        raise ToolError("propose_setup needs the calling agent's context; nothing was filed")
    try:
        view = await service.propose(
            summary=summary,
            changes=changes,
            agent_id=ctx.agent_id,
            session_key=ctx.session_key,
            caller_kind=ctx.caller_kind.value,
        )
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    expires = datetime.fromtimestamp(int(view["expiresAt"]) / 1000, tz=UTC).isoformat()
    channels = _approval_channels(service)
    where = (
        "in the AgentOS console (the approval card; the desktop app decides directly, the "
        "web console first needs the user to run `agentos console --unlock` in their own "
        "terminal and open the link it prints. You cannot do that for them and must never "
        "ask for or repeat a link or secret)"
    )
    approve_in = ["console"]
    if view.get("requiresConsole"):
        where += (
            ". This one cannot be approved from a chat: it changes an agent's own access or "
            "routing, or widens session access"
        )
    else:
        buttons, codes = channels["buttons"], channels["codes"]
        if buttons:
            where += (
                f", or in their direct message with the bot on {', '.join(buttons)} "
                "(a card with Approve and Deny buttons)"
            )
        if codes:
            where += (
                f", or on {', '.join(codes)} with a one-time code the console shows them, "
                "sent to the bot in a direct message"
            )
        approve_in = [*approve_in, *buttons, *codes]
    return json.dumps(
        {
            "proposal_id": view["id"],
            "status": view["status"],
            "summary": view["summary"],
            "expires_at": expires,
            "risks": view["risks"],
            "approve_in": approve_in,
            "console_only": bool(view.get("requiresConsole")),
            "instruction": (
                f"Waiting for the operator's approval {where}. Tell the user what you proposed, "
                "where to approve it, and that nothing changes until they approve it. Never ask "
                "them to reply yes to you: a reply to you does not approve anything. The result "
                "comes back to this chat as a notice; do not report the setup as done before then."
            ),
        }
    )


def _approval_channels(service: Any) -> dict[str, list[str]]:
    """Channel entries whose approvers can decide, by how, if the service knows them."""
    lookup = getattr(service, "approval_channels", None)
    try:
        names = lookup() if callable(lookup) else {}
    except Exception:  # noqa: BLE001 - a hint only
        names = {}
    names = names if isinstance(names, dict) else {}
    return {
        key: [str(n) for n in names.get(key) or []] if isinstance(names.get(key), list) else []
        for key in ("buttons", "codes")
    }
