"""``work.*``: what GitHub work did and why, and stopping a ticket.

The reads cross every session and name people on GitHub, so an agent's
connection is refused. Stopping needs a proved operator: a connection with no
agent binding at all, not even ``unbound``. There is no method that changes
who may ask or which repository is read: ``[work]`` is the owner's config.
"""

from __future__ import annotations

import json
from typing import Any

from agentos.gateway.agent_surface import agent_binding, recognized_agent
from agentos.gateway.rpc.registry import (
    RpcContext,
    RpcHandlerError,
    RpcUnavailableError,
    get_dispatcher,
)
from agentos.work.model import STAGES

_d = get_dispatcher()

DEFAULT_LIMIT = 50
MAX_LIMIT = 100
MAX_EXCERPT = 280


def _refuse_agent(ctx: RpcContext) -> None:
    binding = recognized_agent(ctx)
    if binding is not None:
        raise RpcHandlerError(
            "work.operator_required",
            "GitHub work is the gateway owner's; an agent cannot read it.",
            details=binding.to_dict(),
        )


def _require_operator(ctx: RpcContext, action: str = "Stopping a ticket") -> None:
    binding = agent_binding(ctx)
    if binding is not None:
        raise RpcHandlerError(
            "work.operator_required",
            f"{action} is the owner's decision: an agent cannot make it, and neither "
            "can a connection that proves no owner secret.",
            details=binding.to_dict(),
        )


def _service() -> Any:
    from agentos.gateway.work_wiring import get_work_service

    service = get_work_service()
    if service is None:
        raise RpcUnavailableError("GitHub work is not available in this gateway")
    return service


def _limit(params: dict[str, Any]) -> int:
    value = params.get("limit")
    if value is None:
        return DEFAULT_LIMIT
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_LIMIT:
        raise ValueError(f"params.limit is between 1 and {MAX_LIMIT}")
    return int(value)


def _cursor(params: dict[str, Any]) -> tuple[int, int] | None:
    value = params.get("cursor")
    if value is None:
        return None
    parts = value.split(":") if isinstance(value, str) else []
    if len(parts) != 2 or not all(part.isascii() and part.isdigit() for part in parts):
        raise ValueError("params.cursor is the nextCursor of an earlier page")
    if any(len(part) > 18 for part in parts):
        raise ValueError("params.cursor is the nextCursor of an earlier page")
    return int(parts[0]), int(parts[1])


def _ticket_id(params: dict[str, Any]) -> str | None:
    value = params.get("ticketId")
    if value is not None and (not isinstance(value, str) or not value):
        raise ValueError("params.ticketId is a ticket's id")
    return value


def _stage(params: dict[str, Any]) -> str | None:
    value = params.get("stage")
    if value is not None and (not isinstance(value, str) or value not in STAGES):
        raise RpcHandlerError("INVALID_PARAMS", f"params.stage is one of: {', '.join(STAGES)}")
    return value


def _next(rows: list[dict[str, Any]], limit: int, column: str) -> str | None:
    """The cursor after a full page; ``None`` once there is nothing more."""
    if len(rows) <= limit:
        return None
    last = rows[limit - 1]
    return f"{last[column]}:{last['row_id']}"


def _ticket(row: dict[str, Any], change: dict[str, Any] | None = None) -> dict[str, Any]:
    try:
        opened_by = str(json.loads(row["grant_json"]).get("actor_login") or "")
    except (AttributeError, ValueError):
        opened_by = ""
    return {
        "ticketId": row["ticket_id"],
        "repo": row["repo"],
        "number": row["number"],
        "isPull": bool(row["is_pull"]),
        "title": row["title"],
        "url": row["url"],
        "stage": row["stage"],
        "stageReason": row["stage_reason"],
        "openedBy": opened_by,
        "agentId": row["agent_id"],
        "sessionKey": row["session_key"],
        "attempt": row["attempt"],
        "replyUrl": row["reply_url"],
        "change": change,
        "createdAt": row["created_at_ms"],
        "updatedAt": row["updated_at_ms"],
        "endedAt": row["ended_at_ms"],
    }


def _event(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "eventId": row["event_id"],
        "repoThread": row["thread_key"],
        "actorLogin": row["actor_login"],
        "actorId": row["actor_id"],
        "mentioned": bool(row["mentioned"]),
        "decision": row["decision"],
        "reason": row["reason"],
        "excerpt": row["text"][:MAX_EXCERPT],
        "url": row["url"],
        "ticketId": row["ticket_id"],
        "createdAt": row["created_at_ms"],
        "receivedAt": row["received_at_ms"],
    }


@_d.method("work.status")
async def _handle_work_status(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Whether GitHub is being read, and if not, why."""
    _refuse_agent(ctx)
    status: dict[str, Any] = await _service().status()
    return status


@_d.method("work.tickets")
async def _handle_work_tickets(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Tickets, newest first (``limit`` 1 to 100, default 50); of one ``stage`` when given."""
    _refuse_agent(ctx)
    params = params if isinstance(params, dict) else {}
    limit = _limit(params)
    service = _service()
    rows = await service.store.tickets(
        limit=limit + 1, before=_cursor(params), stage=_stage(params)
    )
    changes = await service.change_store.latest(row["ticket_id"] for row in rows[:limit])
    return {
        "tickets": [_ticket(row, changes.get(row["ticket_id"])) for row in rows[:limit]],
        "nextCursor": _next(rows, limit, "created_at_ms"),
    }


@_d.method("work.events")
async def _handle_work_events(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Comments that were decided, newest first, with the decision and its reason."""
    _refuse_agent(ctx)
    params = params if isinstance(params, dict) else {}
    limit = _limit(params)
    rows = await _service().store.events(
        limit=limit + 1, before=_cursor(params), ticket_id=_ticket_id(params)
    )
    return {
        "events": [_event(row) for row in rows[:limit]],
        "nextCursor": _next(rows, limit, "received_at_ms"),
    }


@_d.method("work.stop")
async def _handle_work_stop(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """End a ticket: cancel its run and post nothing more. A new mention opens a new one."""
    _require_operator(ctx)
    ticket_id = _ticket_id(params if isinstance(params, dict) else {})
    if ticket_id is None:
        raise ValueError("params.ticketId is required")
    service = _service()
    ticket, stopped = await service.stop_ticket(ticket_id)
    if ticket is None:
        raise RpcHandlerError("work.not_found", "No ticket has this id")
    changes = await service.change_store.latest([ticket_id])
    return {"ticket": _ticket(ticket, changes.get(ticket_id)), "stopped": stopped}
