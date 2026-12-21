"""RPC handlers for session goals.

Back the ``/goal`` slash command on the CLI and chat channels. The goal
service itself lives in ``agentos.goals``; boot registers the real one, so a
gateway started without it (or with ``[goals] enabled = false``) answers
``goal.unavailable`` instead of pretending.
"""

from __future__ import annotations

from typing import Any

from agentos.gateway.access import CONTROL_AND_CHANNEL, CONTROL_ONLY
from agentos.gateway.rpc.registry import RpcContext, RpcHandlerError, get_dispatcher
from agentos.gateway.rpc_sessions import rpc_turn_authority
from agentos.gateway.session_read_access import authorize_session_access
from agentos.goals import GoalError, get_goal_service
from agentos.session.keys import canonicalize_session_key
from agentos.tools.authority import narrow_stored_authority, stored_authority_metadata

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


def _console_route(ctx: RpcContext, key: str) -> Any:
    """The console route a ``/goal`` you typed came in on, or ``None``.

    Only for the proved operator on a Control connection with no agent binding
    (``rpc_sessions._operator_origin``): a chat channel, an agent's connection
    and a browser's unsigned passkey session get none. The turn the command
    queues is built from it (``TaskRuntime.send(console_route=...)``), so it
    runs under your permission mode like a wake of your own chain, as derived
    work: the route carries no operator origin.
    """
    from agentos.gateway.routing import build_web_route_envelope
    from agentos.gateway.rpc_sessions import _operator_origin
    from agentos.session.keys import parse_agent_id

    if _operator_origin(ctx, {}) is None:
        return None
    return build_web_route_envelope(
        session_key=key, agent_id=parse_agent_id(key), conn_id=ctx.conn_id
    )


@_d.method("goal.command", CONTROL_AND_CHANNEL)
async def _handle_goal_command(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Run ``/goal <args>``: set, show, pause, resume or clear.

    A goal set or resumed here runs its turns under the ceiling of whoever asked
    (:func:`~agentos.gateway.rpc_sessions.rpc_turn_authority`), like a chat
    message would.
    """
    key = _require_key(params)
    await authorize_session_access(ctx, key, write=True)
    args = str((params or {}).get("args") or "")
    authority = rpc_turn_authority(ctx)
    try:
        text, goal = await _service().handle_command(
            key,
            args,
            origin_authority=stored_authority_metadata(authority) if authority else None,
            narrow=narrow_stored_authority,
            follows=_console_route(ctx, key),
        )
    except GoalError as exc:
        raise RpcHandlerError("goal.invalid", str(exc)) from exc
    return {"key": key, "message": text, "goal": goal.to_public() if goal else None}


@_d.method("goal.get", CONTROL_ONLY)
async def _handle_goal_get(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    key = _require_key(params)
    await authorize_session_access(ctx, key)
    goal = await _service().get(key)
    return {"key": key, "goal": goal.to_public() if goal else None}
