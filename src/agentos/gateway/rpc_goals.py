"""RPC handlers for session goals.

Back the ``/goal`` slash command on the CLI and chat channels. The goal
service itself lives in ``agentos.goals``; boot registers the real one, so a
gateway started without it (or with ``[goals] enabled = false``) answers
``goal.unavailable`` instead of pretending.
"""

from __future__ import annotations

from typing import Any

from agentos.gateway.access import CONTROL_AND_CHANNEL, CONTROL_ONLY
from agentos.gateway.rpc import RpcContext, get_dispatcher
from agentos.gateway.rpc.registry import RpcHandlerError
from agentos.goals import GoalError, get_goal_service
from agentos.session.keys import canonicalize_session_key

_d = get_dispatcher()


def _require_key(params: dict | None) -> str:
    if not isinstance(params, dict) or "key" not in params:
        raise ValueError("params.key is required")
    key = params["key"]
    if not isinstance(key, str) or not key.strip():
        raise ValueError("params.key must be a non-empty string")
    return canonicalize_session_key(key)


def _service() -> Any:
    service = get_goal_service()
    if service is None:
        raise RpcHandlerError("goal.unavailable", "Session goals are not enabled on this gateway.")
    return service


@_d.method("goal.command", CONTROL_AND_CHANNEL)
async def _handle_goal_command(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Run ``/goal <args>``: set, show, pause, resume or clear."""
    key = _require_key(params)
    args = str((params or {}).get("args") or "")
    try:
        text, goal = await _service().handle_command(key, args)
    except GoalError as exc:
        raise RpcHandlerError("goal.invalid", str(exc)) from exc
    return {"key": key, "message": text, "goal": goal.to_public() if goal else None}


@_d.method("goal.get", CONTROL_ONLY)
async def _handle_goal_get(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    key = _require_key(params)
    goal = await _service().get(key)
    return {"key": key, "goal": goal.to_public() if goal else None}
