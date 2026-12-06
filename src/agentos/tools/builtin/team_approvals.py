"""``team_approvals``: a team coordinator denies its own specialists' permission prompts.

A coordinator (the lead agent of a team the ``team`` template wrote: its entry
lists the specialists in ``subagents.allow_agents``) sees the permission
prompts its own specialists raised -- a command (``exec``) or a coding
harness's tool call (``acp``) -- and may DENY one with a reason. It never
approves: approving stays the owner's decision (``exec.approval.resolve``
refuses an agent's connection), and ``action="approve"`` is refused here.

"Its own" is checked on the session rows, not on anything the caller says: the
prompt's session, walked up through ``spawned_by``, must reach the
coordinator's own session, and the session right below it must run one of the
coordinator's specialists. A prompt of the owner's own session, of another
team, or of a session the coordinator did not start is refused, and so is one
raised by a turn the owner typed, in any session (``OWNER_TURN_PARAMS_KEY``;
commands, patches and ``env_set``). A harness prompt (``acp``) does not record
who started its turn: one the owner's turn in a specialist's harness raised is
still the coordinator's to deny.

The specialist reads the reason only in the denied call's result, as
``Denied by coordinator: "<reason>"`` (``application.approval_denial``); it never
enters a transcript as a message. The first answer stands: a prompt the owner
already approved is not denied (``answer_conflict``), and one already denied
stays denied.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

import structlog

from agentos.gateway.approval_queue import (
    OWNER_TURN_PARAMS_KEY,
    clean_deny_reason,
    denial_record,
)
from agentos.session.keys import canonicalize_session_key, normalize_agent_id, parse_agent_id
from agentos.tools.registry import tool
from agentos.tools.types import ToolError, current_tool_context

log = structlog.get_logger(__name__)

TEAM_APPROVALS_TOOL = "team_approvals"
#: Permission prompts a coordinator may deny. Questions (``acp_elicitation``),
#: spend (``flow``) and plugin installs are the owner's alone.
PERMISSION_NAMESPACES: tuple[str, ...] = ("exec", "acp")
#: How far up a prompt's session the walk to the coordinator goes.
MAX_LINEAGE_DEPTH = 8
_TEAM_TEMPLATE = "team"


def _field(row: Any, name: str) -> Any:
    if isinstance(row, Mapping):
        return row.get(name)
    return getattr(row, name, None)


def _specialists(agent_id: str, created_via: Any, created_by: Any, allow: Any) -> frozenset[str]:
    """The agents a team template's coordinator lists, itself and ``*`` left out."""
    if created_via != "template" or created_by != _TEAM_TEMPLATE or not isinstance(allow, list):
        return frozenset()
    own = normalize_agent_id(agent_id)
    return frozenset(
        normalize_agent_id(item)
        for item in allow
        if isinstance(item, str) and item.strip() and item.strip() != "*"
    ) - {own}


async def team_specialists(mgr: Any, agent_id: str) -> frozenset[str]:
    """The specialists *agent_id* leads, or nothing when it is not a team coordinator."""
    get_agent_config = getattr(mgr, "get_agent_config", None)
    if not callable(get_agent_config):
        return frozenset()
    try:
        entry = await get_agent_config(agent_id)
    except Exception:  # noqa: BLE001 - no entry, no team
        return frozenset()
    if not isinstance(entry, Mapping):
        return frozenset()
    subagents = entry.get("subagents")
    allow = subagents.get("allow_agents") if isinstance(subagents, Mapping) else None
    return _specialists(agent_id, entry.get("createdVia"), entry.get("createdBy"), allow)


def surface_for_coordinator(ctx: Any, config: Any, agent_id: str | None) -> None:
    """Offer ``team_approvals`` to a team coordinator's turn (hidden from every other).

    *config* is the gateway config (its ``[[agents]]`` entries); the tool checks
    again, on every call, against the entry as it is then.
    """
    wanted = normalize_agent_id(agent_id or "")
    for entry in getattr(config, "agents", None) or ():
        if normalize_agent_id(getattr(entry, "id", "") or "") != wanted:
            continue
        subagents = getattr(entry, "subagents", None)
        allow = getattr(subagents, "allow_agents", None) if subagents is not None else None
        created_via = getattr(entry, "created_via", None)
        if _specialists(wanted, created_via, getattr(entry, "created_by", None), allow):
            ctx.surfaced_tools = {*(ctx.surfaced_tools or ()), TEAM_APPROVALS_TOOL}
        return


async def _lineage(mgr: Any, session_key: str) -> list[str]:
    """*session_key*, then the sessions that spawned it, nearest first."""
    chain = [session_key]
    current = session_key
    for _ in range(MAX_LINEAGE_DEPTH):
        try:
            row = await mgr.get_session(current)
        except Exception:  # noqa: BLE001 - an unreadable row ends the walk
            row = None
        if row is None:
            break
        parent = _field(row, "spawned_by") or _field(row, "parent_session_key")
        parent = canonicalize_session_key(parent) if isinstance(parent, str) else None
        if not parent or parent in chain:
            break
        chain.append(parent)
        current = parent
    return chain


async def asking_specialist(
    mgr: Any, coordinator_key: str, specialists: frozenset[str], params: Mapping[str, Any]
) -> str | None:
    """The coordinator's specialist session below which *params*' prompt was raised.

    ``None`` unless the prompt's session descends from *coordinator_key*
    through a session of one of *specialists* (the prompt's own session, or a
    harness that specialist started).
    """
    if params.get(OWNER_TURN_PARAMS_KEY) is True:
        # Raised by a turn the owner typed (into the specialist's session too):
        # the owner's to answer.
        return None
    raw = params.get("sessionKey") or params.get("session_key")
    asking = canonicalize_session_key(raw) if isinstance(raw, str) else None
    if not asking or not specialists:
        return None
    chain = await _lineage(mgr, asking)
    if coordinator_key not in chain:
        return None
    index = chain.index(coordinator_key)
    if index == 0:
        # The coordinator's own prompt (the owner's to answer).
        return None
    below = chain[index - 1]
    if normalize_agent_id(parse_agent_id(below)) not in specialists:
        return None
    return below


async def _coordinator() -> tuple[Any, str, frozenset[str]]:
    from agentos.tools.builtin.sessions import _get_session_manager

    ctx = current_tool_context.get()
    session_key = canonicalize_session_key(ctx.session_key if ctx is not None else None)
    if ctx is None or not session_key:
        raise ToolError("team_approvals needs a session")
    agent_id = normalize_agent_id(parse_agent_id(session_key))
    if normalize_agent_id(ctx.agent_id or "") != agent_id:
        raise ToolError("team_approvals is only for a team coordinator's own session")
    mgr = _get_session_manager()
    specialists = await team_specialists(mgr, agent_id)
    if not specialists:
        raise ToolError(
            "team_approvals is only for a team coordinator (an agent a team was created "
            "with, whose subagents.allow_agents lists its specialists)"
        )
    return mgr, session_key, specialists


def _row(entry: Mapping[str, Any], specialist: str) -> dict[str, Any]:
    from agentos.gateway.approval_queue import approval_display_title

    params = entry.get("params") or {}
    return {
        "approval_id": entry.get("id"),
        "kind": entry.get("namespace"),
        "title": approval_display_title(str(entry.get("namespace")), params),
        "session_key": params.get("sessionKey") or params.get("session_key"),
        "specialist_session_key": specialist,
        "created_at": entry.get("created_at"),
    }


@tool(
    name=TEAM_APPROVALS_TOOL,
    description=(
        "For a team coordinator: list the permission prompts your own specialists (and "
        "the coding harnesses they started) are waiting on, or deny one with a reason "
        "they will read in the denied call's result. You can never approve: only the "
        "user approves. Prompts of other teams or of the user's own sessions are not "
        "yours."
    ),
    params={
        "action": {
            "type": "string",
            "enum": ["list", "deny"],
            "description": "list = your specialists' waiting prompts; deny = refuse one",
        },
        "approval_id": {
            "type": "string",
            "description": "The prompt to deny (from list); required for deny",
        },
        "reason": {
            "type": "string",
            "description": "Why, in one line (required for deny; at most 300 characters)",
        },
    },
    required=["action"],
    # Offered only to a team coordinator's turn (``surface_for_coordinator``).
    exposed_by_default=False,
)
async def team_approvals(
    action: str, approval_id: str | None = None, reason: str | None = None
) -> str:
    from agentos.gateway.approval_queue import ApprovalAnswerConflictError, get_approval_queue

    if action == "approve":
        raise ToolError(
            "A coordinator cannot approve a prompt: only the user approves. Deny it with "
            "a reason, or leave it for the user."
        )
    if action not in ("list", "deny"):
        raise ToolError(f"Invalid action: {action}. Must be list|deny")
    mgr, coordinator_key, specialists = await _coordinator()
    queue = get_approval_queue()

    if action == "list":
        rows: list[dict[str, Any]] = []
        for namespace in PERMISSION_NAMESPACES:
            for item in queue.list_pending(namespace):
                params = item.get("params") or {}
                below = await asking_specialist(mgr, coordinator_key, specialists, params)
                if below is not None:
                    rows.append(_row(item, below))
        return json.dumps({"action": "list", "pending": rows}, ensure_ascii=False)

    if not approval_id:
        raise ToolError("'approval_id' required for deny")
    try:
        cleaned = clean_deny_reason(reason)
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    if cleaned is None:
        raise ToolError("'reason' required for deny: say why, in one line")
    try:
        entry = queue.get(approval_id)
    except KeyError as exc:
        raise ToolError(f"No such prompt: {approval_id}") from exc
    below = (
        await asking_specialist(mgr, coordinator_key, specialists, entry.params)
        if entry.namespace in PERMISSION_NAMESPACES
        else None
    )
    if below is None:
        # One answer for every prompt that is not yours: nothing about it leaks.
        raise ToolError(
            f"Not your team's prompt: {approval_id}. A coordinator denies only the "
            "permission prompts of its own specialists."
        )
    try:
        queue.resolve(
            approval_id,
            False,
            resolved_by="coordinator",
            denial=denial_record("coordinator", cleaned),
        )
    except ApprovalAnswerConflictError as exc:
        raise ToolError(
            f"answer_conflict: {approval_id} was already approved; the first answer stands."
        ) from exc
    log.info(
        "team_approvals.denied",
        approval_id=approval_id,
        coordinator=coordinator_key,
        specialist=below,
    )
    return json.dumps(
        {"action": "deny", "approval_id": approval_id, "status": "denied"}, ensure_ascii=False
    )
