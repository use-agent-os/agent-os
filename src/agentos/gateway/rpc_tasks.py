"""``tasks.active``: the work queued and running in every session, and what just ended.

The Task Manager's read. Rows come from the task runtime (queued and running
tasks, with the tool a running turn is in) and its ledger (finished tasks),
joined with each session's row (name, parent, running token and cost totals)
and, for a coding-agent harness, a few words on what it is doing.

It is the operator's own view across every session: an agent's connection is
refused (``tasks.operator_required``), whichever way the gateway recognized
it. A row never carries a process id, a working directory, a command, a
tool's arguments or any other path: a harness's activity is reduced to its
ACP tool kind, and a tool name is kept only when it is a tool identifier.

Stopping goes through the existing methods each row names in ``cancel``:
``sessions.abort`` (with ``taskId``) or ``acp.cancel``.
"""

from __future__ import annotations

import time
from typing import Any

import structlog

from agentos import run_kinds
from agentos.gateway.rpc.registry import RpcContext, RpcHandlerError, get_dispatcher
from agentos.gateway.session_services import get_session_storage
from agentos.session.models import AgentTaskStatus

log = structlog.get_logger(__name__)

_d = get_dispatcher()

DEFAULT_RECENT_LIMIT = 50
MAX_RECENT_LIMIT = 200
#: Finished rows read per row asked for: ``System`` runs and rows of other
#: kinds are dropped after the read, so read more than will be shown.
_RECENT_OVERREAD = 3

KINDS = ("main", "channel", "subagent", "acp", "cron", "heartbeat", "memory")
#: Runs the gateway starts for itself, listed only when asked for by ``kinds``.
SYSTEM_KINDS = frozenset({"heartbeat", "memory"})
DEFAULT_KINDS = frozenset(KINDS) - SYSTEM_KINDS

_KIND_OF_RUN = {
    run_kinds.CHANNEL_TURN: "channel",
    run_kinds.CRON_TURN: "cron",
    run_kinds.HEARTBEAT: "heartbeat",
    run_kinds.SUBAGENT: "subagent",
    run_kinds.ACP: "acp",
    run_kinds.MEMORY_NUDGE: "memory",
}

_LIVE_STATUSES = frozenset({AgentTaskStatus.QUEUED.value, AgentTaskStatus.RUNNING.value})

#: ``activity_kind`` values a harness row may show; anything else is ``other``.
_ACP_ACTIVITY_KINDS = frozenset(
    {"read", "edit", "delete", "move", "search", "execute", "think", "fetch", "other", "text"}
)


def _refuse_agent(ctx: RpcContext) -> None:
    from agentos.gateway.agent_surface import recognized_agent

    binding = recognized_agent(ctx)
    if binding is not None:
        raise RpcHandlerError(
            "tasks.operator_required",
            "The task list is the gateway owner's.",
            details=binding.to_dict(),
        )


def _kinds_param(value: Any) -> frozenset[str]:
    if value is None:
        return DEFAULT_KINDS
    if not isinstance(value, list) or not all(isinstance(k, str) for k in value):
        raise ValueError("params.kinds is a list of task kinds")
    unknown = sorted(set(value) - set(KINDS))
    if unknown:
        raise ValueError(f"Unknown task kinds: {', '.join(unknown)}")
    return frozenset(value)


def _recent_limit_param(value: Any) -> int:
    if value is None:
        return DEFAULT_RECENT_LIMIT
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("params.recentLimit is a whole number")
    limit: int = value
    return max(1, min(limit, MAX_RECENT_LIMIT))


def _is_acp_row(session: Any) -> bool:
    origin = getattr(session, "origin", None) if session is not None else None
    return isinstance(origin, dict) and origin.get("kind") == "acp"


def _kind(run_kind: str, session: Any) -> str:
    if _is_acp_row(session):
        # A message typed into a coding-agent session runs in its harness too.
        return "acp"
    return _KIND_OF_RUN.get(run_kind, "main")


def _usage(session: Any) -> dict[str, Any]:
    if session is None:
        return {"totalTokens": 0, "costUsd": 0.0}
    total = int(getattr(session, "total_tokens", 0) or 0)
    if not total:
        total = int(getattr(session, "input_tokens", 0) or 0) + int(
            getattr(session, "output_tokens", 0) or 0
        )
    return {"totalTokens": total, "costUsd": float(getattr(session, "total_cost_usd", 0.0) or 0.0)}


def _title(session: Any) -> str | None:
    for attr in ("display_name", "label"):
        value = getattr(session, attr, None) if session is not None else None
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _session_parent(session: Any) -> str | None:
    for attr in ("parent_session_key", "spawned_by"):
        value = getattr(session, attr, None) if session is not None else None
        if isinstance(value, str) and value:
            return value
    return None


def _acp_activity(described: dict[str, Any]) -> dict[str, Any]:
    """What a harness is doing, from the ACP manager's status: the step's kind,
    the turn's tool count and time. Not its ``activity`` label (it can name a
    command or a file), ``cwd``, ``pid`` or any other field."""
    kind = described.get("activity_kind")
    if kind is not None:
        kind = kind if isinstance(kind, str) and kind in _ACP_ACTIVITY_KINDS else "other"
    calls = described.get("turn_tool_calls")
    elapsed = described.get("turn_elapsed_s")
    name = described.get("agent_name")
    return {
        "kind": kind,
        "toolCalls": calls if isinstance(calls, int) and not isinstance(calls, bool) else 0,
        "turnElapsedS": (
            float(elapsed)
            if isinstance(elapsed, int | float) and not isinstance(elapsed, bool)
            else None
        ),
        "live": described.get("live") is True,
        "agentName": name if isinstance(name, str) and name else None,
    }


def _acp_states(ctx: RpcContext) -> dict[str, dict[str, Any]]:
    """The ACP manager's status of each harness session, by session key."""
    from agentos.gateway.rpc_acp import get_acp_manager

    try:
        manager = get_acp_manager(ctx)
        lister = getattr(manager, "list_sessions", None) if manager is not None else None
        rows = lister() if callable(lister) else []
    except Exception:  # noqa: BLE001 - the list still answers, without harness detail
        log.debug("tasks.active.acp_status_failed", exc_info=True)
        return {}
    states: dict[str, dict[str, Any]] = {}
    for row in rows or []:
        if isinstance(row, dict) and isinstance(row.get("session_key"), str):
            states[row["session_key"]] = row
    return states


async def _sessions(storage: Any, keys: list[str]) -> dict[str, Any]:
    get_session = getattr(storage, "get_session", None)
    found: dict[str, Any] = {}
    if not callable(get_session):
        return found
    for key in keys:
        try:
            found[key] = await get_session(key)
        except Exception:  # noqa: BLE001 - one unreadable row leaves its totals at zero
            log.debug("tasks.active.session_read_failed", exc_info=True)
            found[key] = None
    return found


def _status(value: Any) -> str:
    return str(getattr(value, "value", value))


@_d.method("tasks.active")
async def _handle_tasks_active(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Queued and running tasks in every session (oldest first), then, with
    ``includeRecent``, the latest finished ones (``recentLimit``, default 50,
    at most 200; newest first).

    ``kinds`` keeps only those kinds; without it every kind but the gateway's
    own ``heartbeat`` and ``memory`` runs.
    """
    _refuse_agent(ctx)
    params = params if isinstance(params, dict) else {}
    kinds = _kinds_param(params.get("kinds"))
    include_recent = params.get("includeRecent") is True
    recent_limit = _recent_limit_param(params.get("recentLimit"))

    runtime = getattr(ctx, "task_runtime", None)
    live_reader = getattr(runtime, "live_tasks", None)
    live = list(live_reader()) if callable(live_reader) else []
    live_ids = {view.task_id for view in live}

    recent: list[Any] = []
    lister = getattr(runtime, "list", None)
    if include_recent and callable(lister):
        rows = await lister(limit=recent_limit * _RECENT_OVERREAD)
        recent = [
            row
            for row in reversed(rows)  # the ledger lists oldest first
            if row.task_id not in live_ids and _status(row.status) not in _LIVE_STATUSES
        ]

    storage = get_session_storage(getattr(ctx, "session_manager", None))
    keys = list(dict.fromkeys([v.session_key for v in live] + [r.session_key for r in recent]))
    sessions = await _sessions(storage, keys)
    acp = _acp_states(ctx)

    tasks: list[dict[str, Any]] = []
    for view in live:
        session = sessions.get(view.session_key)
        kind = _kind(view.run_kind, session)
        if kind not in kinds:
            continue
        row: dict[str, Any] = {
            "taskId": view.task_id,
            "sessionKey": view.session_key,
            "agentId": view.agent_id,
            "kind": kind,
            "status": _status(view.status),
            "queuedAt": view.queued_at_ms,
            "startedAt": view.started_at_ms,
            "finishedAt": None,
            "parentSessionKey": view.parent_session_key or _session_parent(session),
            "title": _title(session),
            "currentTool": view.current_tool,
            "toolStartedAt": view.tool_started_ms,
            "usage": _usage(session),
            "cancel": "acp" if kind == "acp" else "session",
        }
        if kind == "acp" and view.session_key in acp:
            row["acpActivity"] = _acp_activity(acp[view.session_key])
        tasks.append(row)

    shown_recent = 0
    for record in recent:
        if shown_recent >= recent_limit:
            break
        session = sessions.get(record.session_key)
        kind = _kind(record.run_kind, session)
        if kind not in kinds:
            continue
        shown_recent += 1
        tasks.append(
            {
                "taskId": record.task_id,
                "sessionKey": record.session_key,
                "agentId": record.agent_id,
                "kind": kind,
                "status": _status(record.status),
                "queuedAt": record.created_at,
                "startedAt": record.started_at,
                "finishedAt": record.finished_at,
                "parentSessionKey": _session_parent(session),
                "title": _title(session),
                "currentTool": None,
                "toolStartedAt": None,
                "usage": _usage(session),
                "cancel": None,
            }
        )
    return {"tasks": tasks, "now": int(time.time() * 1000)}
