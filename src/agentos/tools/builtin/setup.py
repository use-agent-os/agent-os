"""The ``propose_setup`` tool: an agent files setup changes for the operator.

The tool files one proposal and returns at once. It never writes config and never decides
whether the change applies: the gateway does, from the turn's own context
(``gateway.setup_auto_apply``). The operator's own request on a proved surface with
unrestricted authority applies at once and the reply says so; any other waits for the
operator's decision, and the outcome comes back to this session as a notice. The service is
injected by gateway boot (like ``agents_list``), so this module does not import the gateway.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from agentos.agents.setup_schema import (
    DELEGATION_MODES,
    MAX_OPERATIONS,
    MAX_TEAM_ROLES,
    OPERATION_NAMES,
    ROLE_NAMES,
    SESSION_VISIBILITIES,
)
from agentos.tools.registry import tool
from agentos.tools.types import ToolError, current_tool_context

_service: Any = None
_MAX_CHANGE_LINES = 12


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

_ROLE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "description": "One custom team role. Persona and instructions are at most 8 KB each.",
    "properties": {
        "id": {"type": "string", "description": "lowercase role id, e.g. seo"},
        "name": {"type": "string"},
        "description": {"type": "string"},
        "persona": {"type": "string", "description": "who the agent is (its SOUL.md)"},
        "instructions": {"type": "string", "description": "how it works (its AGENTS.md)"},
        "skills": {"type": "array", "items": {"type": "string"}},
        "model": {"type": "string"},
        "avatar": {"type": "string", "description": "an emoji or an https:// image URL"},
    },
    "required": ["id"],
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
        "coordinator": {
            "type": "string",
            "description": "id of the team's coordinator (with roles: one of the role ids)",
        },
        "roles": {
            "type": "array",
            "minItems": 2,
            "maxItems": MAX_TEAM_ROLES,
            "items": _ROLE_SCHEMA,
            "description": "custom roles for team.create; the coordinator may hand work to all",
        },
        "persona": {"type": "string"},
        "instructions": {"type": "string"},
        "avatar": {"type": "string"},
        "overwrite": {"type": "boolean", "description": "replace seed files already there"},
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
        "Set up agents, teams or routing for the gateway owner. One call files the whole plan "
        "(a team plus the chat routes to it). Ops: agent.create (optional role), team.create "
        "(prefix, coordinator; or custom roles with persona, instructions, skills, model and "
        "avatar, up to 12, counted as one change), binding.add / binding.remove (route a chat "
        "to an agent), agent.set (skills, model, delegation_mode, allow_agents), "
        "agent.persona.set (an agent's persona, instructions, name, avatar; overwrite to "
        "replace files already there), session_access.set (visibility, agent_to_agent, "
        "allow_pairs). Ask the user first for anything missing: "
        "which chat, which team, which agent. When the gateway owner asked for this themself "
        "in their own chat and this session has full access, the gateway applies it at once and "
        "the reply says status applied, with what changed and how to undo it: report it in "
        "one or two sentences (the key changes, a restart if one is needed, and that they can "
        "undo it). Otherwise it waits for the gateway owner's approval and the reply says where: "
        "tell them what you proposed and where to approve it, and never say it is done. Never "
        "ask them to reply yes to you: that approves nothing. To take back a change that was "
        "applied, call again with only undo set to its proposal id; it follows the same rules."
    ),
    params={
        "summary": {
            "type": "string",
            "description": "One sentence the gateway owner reads on the approval card.",
        },
        "changes": {
            "type": "array",
            "minItems": 1,
            "maxItems": MAX_OPERATIONS,
            "items": _CHANGE_SCHEMA,
            "description": "The typed changes, applied together or not at all.",
        },
        "undo": {
            "type": "string",
            "description": "The id of an applied proposal to undo; give it instead of changes.",
        },
    },
    required=[],
    # One tool_search away: it costs no schema in ordinary requests.
    defer_loading=True,
)
async def propose_setup(
    summary: str | None = None,
    changes: list[dict[str, Any]] | None = None,
    undo: str | None = None,
) -> str:
    service = _service
    if service is None:
        raise ToolError("Setup proposals are not available in this gateway")
    ctx = current_tool_context.get()
    if ctx is None:
        # Fail closed: a filing with no caller would be booked to main, and main
        # is the agent the operator trusts most.
        raise ToolError("propose_setup needs the calling agent's context; nothing was filed")
    if undo is not None and (changes or summary):
        raise ToolError("give either undo, or summary and changes, not both")
    if undo is None and not (changes and summary):
        raise ToolError("summary and changes are required (or undo, to take back a change)")
    caller = {
        "agent_id": ctx.agent_id,
        "session_key": ctx.session_key,
        "caller_kind": ctx.caller_kind.value,
        "tool_context": ctx,
    }
    try:
        if undo is not None:
            view = await service.propose_revert(str(undo), **caller)
        else:
            view = await service.propose(summary=summary, changes=changes, **caller)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    auto = view.get("auto") or {}
    if auto.get("decision") == "applied":
        return _applied_reply(view, auto)
    return _pending_reply(service, view, auto)


def _change_lines(rows: list[dict[str, Any]]) -> list[str]:
    """One short line per changed path; the whole diff stays on the proposal."""
    lines: list[str] = []
    for row in rows[:_MAX_CHANGE_LINES]:
        before, after = row.get("before"), row.get("after")
        if before is None:
            lines.append(f"added {row['path']}")
        elif after is None:
            lines.append(f"removed {row['path']}")
        else:
            lines.append(f"changed {row['path']}")
    if len(rows) > _MAX_CHANGE_LINES:
        lines.append(f"... and {len(rows) - _MAX_CHANGE_LINES} more")
    return lines


def _applied_reply(view: dict[str, Any], auto: dict[str, Any]) -> str:
    """The tool result for a proposal the gateway applied (or tried to) at once."""
    pid = view["id"]
    is_undo = view.get("kind") == "revert"
    if view["status"] != "applied":
        why = auto.get("failure") or "it could not be applied"
        return json.dumps(
            {
                "proposal_id": pid,
                "status": "failed",
                "applied": False,
                "instruction": (
                    f"Not applied ({why}). Nothing changed. Tell the user why in a sentence; "
                    "file a new proposal only if they still want it."
                ),
            }
        )
    result = view.get("result") or {}
    restart = bool(result.get("restartRequired"))
    kept = result.get("keptWorkspaces") or {}
    reply: dict[str, Any] = {
        "proposal_id": pid,
        "status": "applied",
        "applied": True,
        "summary": view["summary"],
        "changes": _change_lines(view.get("changes") or []),
        "restart_required": restart,
    }
    # A proposal that changed no config (only an agent's persona files) has nothing to undo.
    files_only = not is_undo and not view.get("changes")
    if not is_undo and not files_only:
        reply["undo"] = {"how": "call propose_setup with undo set to this proposal_id"}
    if kept:
        reply["kept_workspaces"] = sorted(kept.values())
    tail = " The change needs a gateway restart to take effect." if restart else ""
    if is_undo:
        tail += " The removed agents' workspaces stay on disk." if kept else ""
        instruction = (
            "Applied: the earlier change was undone." + tail + " Tell the user in one or two "
            "sentences what was reverted."
        )
    elif files_only:
        instruction = (
            "Applied at once because the gateway owner asked for it themself." + tail + " Tell the "
            "user in one or two sentences what was written. It only wrote workspace files, so "
            "there is no Undo; another persona change can replace them."
        )
    else:
        instruction = (
            "Applied at once because the gateway owner asked for it themself." + tail + " Tell the "
            "user in one or two sentences: the key changes, any restart needed, and that they "
            f"can undo it (Undo on the card, or ask you to undo proposal {pid})."
        )
    reply["instruction"] = instruction
    return json.dumps(reply)


def _pending_reply(service: Any, view: dict[str, Any], auto: dict[str, Any]) -> str:
    """The tool result for a proposal that waits for the operator's decision."""
    expires = datetime.fromtimestamp(int(view["expiresAt"]) / 1000, tz=UTC).isoformat()
    channels = _approval_channels(service)
    where = (
        "in the AgentOS console (the approval card; the desktop app decides directly, the "
        "web console first needs the user to unlock it once: they run `agentos console "
        "--unlock` in their own terminal and open the link it prints. You cannot do that for "
        "them and must never ask for or repeat a link or secret)"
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
    why = auto.get("reasonText")
    return json.dumps(
        {
            "proposal_id": view["id"],
            "status": view["status"],
            "applied": False,
            "summary": view["summary"],
            "expires_at": expires,
            "risks": view["risks"],
            "approve_in": approve_in,
            "console_only": bool(view.get("requiresConsole")),
            "waiting_because": why,
            "instruction": (
                f"Waiting for the gateway owner's approval {where}. Tell the user what you "
                "proposed, where to approve it, and that nothing changes until they approve it. "
                "Never ask them to reply yes to you: a reply to you does not approve anything. The "
                "result comes back to this chat as a notice; do not report the setup as done "
                "before then."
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
