"""``tasks.active``: the work queued and running in every session, and what just ended.

The Task Manager's read. Rows come from the task runtime (queued and running
tasks, with the tool a running turn is in) and its ledger (finished tasks),
joined with each session's row (name, parent, running token and cost totals)
and, for a coding-agent harness, a few words on what it is doing.

It is the operator's own view across every session: an agent's connection is
refused (``tasks.operator_required``), whichever way the gateway recognized
it. A row never carries a process id, a working directory, a command or a
tool's arguments. A coding-agent (ACP) row has no ``currentTool`` (its
harness names steps with free-text labels, which can be a file name): its
activity is reduced to the ACP step kind. Any other row's ``currentTool`` is
the tool's identifier (``exec_command``, ``mcp__server__tool``), never a label.

Finished rows are the ones that ended last, read in a cost bounded by
``recentLimit`` (``SessionStorage.list_finished_agent_tasks``).

Stopping goes through the existing methods each row names in ``cancel``:
``sessions.abort`` (with ``taskId``) or ``acp.cancel``.
"""

from __future__ import annotations

import inspect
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
#: Run kinds whose kind a coding-agent session does not change (``_kind``).
_FIXED_RUN_KINDS = frozenset({run_kinds.HEARTBEAT, run_kinds.MEMORY_NUDGE, run_kinds.ACP})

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
    if not 1 <= limit <= MAX_RECENT_LIMIT:
        raise ValueError(f"params.recentLimit is between 1 and {MAX_RECENT_LIMIT}")
    return limit


def _excluded_run_kinds(kinds: frozenset[str]) -> frozenset[str]:
    """Run kinds whose finished rows cannot be shown for *kinds*, skipped by the read.

    Any run in a coding-agent session lists as ``acp``, so while ``acp`` is
    asked for only the run kinds a session does not change are skipped.
    """
    return frozenset(
        run_kind
        for run_kind, kind in _KIND_OF_RUN.items()
        if kind not in kinds and (run_kind in _FIXED_RUN_KINDS or "acp" not in kinds)
    )


def _only_run_kinds(kinds: frozenset[str]) -> frozenset[str] | None:
    """With neither ``main`` nor ``acp`` asked for, the only run kinds whose
    finished rows can be shown, read by name; ``None`` otherwise.

    Turns typed into a session have many run kinds (``session_turn``,
    ``default``, ...) and any of them lists as ``acp`` in a coding-agent
    session, so a read that may show ``main`` or ``acp`` rows can only skip
    the kinds it cannot show (``_excluded_run_kinds``).
    """
    if "main" in kinds or "acp" in kinds:
        return None
    return frozenset(run_kind for run_kind, kind in _KIND_OF_RUN.items() if kind in kinds)


def _is_acp_row(session: Any) -> bool:
    origin = getattr(session, "origin", None) if session is not None else None
    return isinstance(origin, dict) and origin.get("kind") == "acp"


def _kind(run_kind: str, session: Any) -> str:
    if run_kind not in _FIXED_RUN_KINDS and _is_acp_row(session):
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


async def _acp_states(ctx: RpcContext) -> dict[str, dict[str, Any]]:
    """The ACP manager's status of each harness session, by session key."""
    from agentos.gateway.rpc_acp import get_acp_manager

    states: dict[str, dict[str, Any]] = {}
    try:
        manager = get_acp_manager(ctx)
        lister = getattr(manager, "list_sessions", None) if manager is not None else None
        rows = lister() if callable(lister) else []
        if inspect.isawaitable(rows):
            rows = await rows
        for row in rows or []:
            if isinstance(row, dict) and isinstance(row.get("session_key"), str):
                states[row["session_key"]] = row
    except Exception:  # noqa: BLE001 - the list still answers, without harness detail
        log.debug("tasks.active.acp_status_failed", exc_info=True)
        return {}
    return states


async def _sessions(storage: Any, keys: list[str]) -> dict[str, Any]:
    """The session rows of *keys*: one batched read when the store has it."""
    if not keys:
        return {}
    batch = getattr(storage, "get_sessions_by_keys", None)
    if callable(batch):
        try:
            return dict(await batch(keys))
        except Exception:  # noqa: BLE001 - read them one by one instead
            log.debug("tasks.active.session_batch_read_failed", exc_info=True)
    get_session = getattr(storage, "get_session", None)
    found: dict[str, Any] = {}
    if not callable(get_session):
        return found
    for key in keys:
        try:
            found[key] = await get_session(key)
        except Exception:  # noqa: BLE001 - an unreadable row leaves its name and totals empty
            log.debug("tasks.active.session_read_failed", exc_info=True)
    return found


def _status(value: Any) -> str:
    return str(getattr(value, "value", value))


async def _finished(runtime: Any, *, limit: int, kinds: frozenset[str]) -> list[Any]:
    """The latest finished ledger rows that may be shown, the latest first."""
    reader = getattr(runtime, "list_finished", None)
    if not callable(reader):
        return []
    rows = await reader(
        limit=limit,
        exclude_run_kinds=_excluded_run_kinds(kinds),
        only_run_kinds=_only_run_kinds(kinds),
    )
    return [row for row in rows if _status(row.status) not in _LIVE_STATUSES]


@_d.method("tasks.active")
async def _handle_tasks_active(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Queued and running tasks in every session (oldest first), then, with
    ``includeRecent``, the ones that finished last (``recentLimit``, default
    50, 1 to 200; the latest first). ``includeLive: false`` leaves out the
    queued and running ones (a client re-reading only what finished).

    ``kinds`` keeps only those kinds; without it every kind but the gateway's
    own ``heartbeat`` and ``memory`` runs.
    """
    _refuse_agent(ctx)
    params = params if isinstance(params, dict) else {}
    kinds = _kinds_param(params.get("kinds"))
    include_live = params.get("includeLive") is not False
    include_recent = params.get("includeRecent") is True
    recent_limit = _recent_limit_param(params.get("recentLimit"))

    runtime = getattr(ctx, "task_runtime", None)
    live_reader = getattr(runtime, "live_tasks", None)
    live = list(live_reader()) if include_live and callable(live_reader) else []
    live_ids = {view.task_id for view in live}
    recent = (
        [
            r
            for r in await _finished(runtime, limit=recent_limit, kinds=kinds)
            if r.task_id not in live_ids
        ]
        if include_recent
        else []
    )

    storage = get_session_storage(getattr(ctx, "session_manager", None))
    keys = list(dict.fromkeys([v.session_key for v in live] + [r.session_key for r in recent]))
    sessions = await _sessions(storage, keys)
    acp = await _acp_states(ctx) if live else {}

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
            # A harness names its steps with free-text labels: never shown. A
            # row whose session could not be read may be a harness's: fail closed.
            "currentTool": None if kind == "acp" or session is None else view.current_tool,
            "toolStartedAt": view.tool_started_ms,
            "usage": _usage(session),
            "cancel": "acp" if kind == "acp" else "session",
        }
        if kind == "acp" and view.session_key in acp:
            row["acpActivity"] = _acp_activity(acp[view.session_key])
        tasks.append(row)

    for record in recent:
        session = sessions.get(record.session_key)
        kind = _kind(record.run_kind, session)
        if kind not in kinds:
            continue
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
