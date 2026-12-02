"""goal tool: read and drive the session's goal from inside a turn.

``/goal`` is the user's command; this tool is the agent's side of it. The agent
can look at the goal, set one for a long task, refine it, and declare it
complete, which ends the continuation loop without waiting for the judge. It
cannot resume, un-pause or clear a goal: stopping and restarting the loop stays
with the user.
"""

from __future__ import annotations

import json
from typing import Any

from agentos.goals import (
    HARD_MAX_TURNS,
    Goal,
    GoalError,
    get_goal_service,
)
from agentos.tools.authority import (
    AUTHORITY_METADATA_KEY,
    authority_from_stored_metadata,
    narrow_authority,
    stored_authority_metadata,
)
from agentos.tools.registry import tool
from agentos.tools.types import SafeToolError, current_tool_context

_ACTIONS = ("get", "set", "update", "complete")


def _narrow_origin(current: dict[str, Any] | None, new: dict[str, Any]) -> dict[str, Any] | None:
    """The more restricted of the goal's stored ceiling and a refining turn's
    (both in stored form: :func:`~agentos.tools.authority.stored_authority_metadata`)."""
    refined = authority_from_stored_metadata({AUTHORITY_METADATA_KEY: new})
    if refined is None or current is None:
        return new if current is None else current
    return stored_authority_metadata(
        narrow_authority(refined, authority_from_stored_metadata({AUTHORITY_METADATA_KEY: current}))
    )


def _payload(goal: Goal | None, **extra: Any) -> str:
    return json.dumps({"goal": goal.to_public() if goal else None, **extra})


@tool(
    name="goal",
    description=(
        "Read or drive this session's goal, the objective that keeps being worked on "
        "turn after turn until it is judged done. Actions: get (show it); set (start "
        "a goal for a long multi-step task; optional max_turns); update (refine the "
        "objective or leave a note for the next turn); complete (the goal is fully "
        "achieved: pass a one-line summary, the loop stops). Call complete only when "
        "the outcome is actually delivered, not planned."
    ),
    params={
        "action": {"type": "string", "enum": list(_ACTIONS), "description": "What to do."},
        "objective": {
            "type": "string",
            "description": "The goal text, for set; the revised goal, for update.",
        },
        "note": {
            "type": "string",
            "description": "update: what the next turn should do first.",
        },
        "summary": {"type": "string", "description": "complete: one line on what was achieved."},
        "max_turns": {
            "type": "integer",
            "description": f"set: turn cap, at most {HARD_MAX_TURNS}.",
        },
    },
    required=["action"],
    defer_loading=True,
)
async def goal(
    action: str,
    objective: str | None = None,
    note: str | None = None,
    summary: str | None = None,
    max_turns: int | None = None,
) -> str:
    service = get_goal_service()
    if service is None:
        raise SafeToolError("Session goals are not enabled on this gateway.")
    ctx = current_tool_context.get()
    session_key = getattr(ctx, "session_key", None) or ""
    # Only a turn that runs on someone else's behalf carries a ceiling; the
    # goal's continuation turns then run under it, not the session's envelope.
    ceiling = getattr(ctx, "authority_ceiling", None)
    # Stored with the goal: the root token stays in memory, the row keeps its hash.
    origin = stored_authority_metadata(ceiling) if ceiling is not None else None
    if not session_key:
        raise SafeToolError("The goal tool needs a session.")
    action = (action or "").strip().lower()
    try:
        if action == "get":
            return _payload(await service.get(session_key))
        if action == "set":
            current = await service.get(session_key)
            if current is not None and current.status == "active":
                raise GoalError(
                    "This session already has an active goal. Use update to refine it, "
                    "or complete when it is achieved."
                )
            # The first turn is the one already running: nothing to queue yet.
            created = await service.set_goal(
                session_key,
                objective or "",
                max_turns=max_turns,
                start=False,
                origin_authority=origin,
            )
            return _payload(created, message="Goal set; it continues after each turn.")
        if action == "update":
            if not (objective or note):
                raise GoalError("update needs an objective or a note")
            updated = await service.agent_update(
                session_key,
                objective=objective,
                note=note,
                origin_authority=origin,
                narrow=_narrow_origin,
            )
            return _payload(updated)
        if action == "complete":
            done = await service.agent_complete(session_key, summary or "")
            return _payload(done, message="Goal marked done; no further goal turns will run.")
    except GoalError as exc:
        raise SafeToolError(str(exc)) from exc
    raise SafeToolError(f"action must be one of: {', '.join(_ACTIONS)}")
