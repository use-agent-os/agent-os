"""``sessions.children``: the subagent and coding-agent runs one session spawned.

``sessions.list`` is the newest N sessions of the whole gateway, so the
children of an older parent fall off its page, and its rows carry the child's
whole grounded task prompt in ``origin``. This method answers for one parent:
a short row per child in spawn order, paged with its own limit.
"""

from __future__ import annotations

import time
from typing import Any

from agentos.gateway.access import CONTROL_ONLY
from agentos.gateway.protocol import ErrorCode
from agentos.gateway.rpc.registry import (
    RpcContext,
    RpcHandlerError,
    get_dispatcher,
    require_params_dict,
)
from agentos.gateway.rpc_sessions import (
    _enum_value,
    _list_task_rows_by_session,
    _require_key,
    _session_turn_model,
)
from agentos.gateway.session_read_access import authorize_session_read
from agentos.gateway.session_services import get_session_storage
from agentos.session.attempts import attempt_fields
from agentos.session.keys import canonicalize_session_key
from agentos.session.status_notes import status_note_of

_d = get_dispatcher()

DEFAULT_LIMIT = 100
MAX_LIMIT = 500
LABEL_CHARS = 80
#: Children listed per storage round-trip when the storage has no ordered
#: child query (test doubles, older stand-ins).
_FALLBACK_PAGE = 200

#: Task status -> the five states a client renders.
_TASK_STATES = {
    "queued": "queued",
    "running": "running",
    "succeeded": "done",
    "failed": "failed",
    "timeout": "failed",
    "abandoned": "failed",
    # A refused turn (a request hook's veto) did not finish its work.
    "blocked": "failed",
    "cancelled": "cancelled",
}
#: Session row status -> state, for a child without any task row.
_SESSION_STATES = {
    "running": "running",
    "done": "done",
    "failed": "failed",
    "timeout": "failed",
    "killed": "cancelled",
}
_TERMINAL = frozenset({"done", "failed", "cancelled"})
#: A status this module does not know (a newer writer, a bad row) is shown as
#: failed, never as running: a stuck "Working" row is worse than a red one.
#: ``task_status`` keeps the raw value.
_UNKNOWN_STATE = "failed"


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def child_label(session: Any) -> tuple[str, str]:
    """``(label, source)``: the session name, else the task's first line, else the key.

    Never the grounded execution prompt, and never more than :data:`LABEL_CHARS`.
    """
    name = str(getattr(session, "display_name", None) or "").strip()
    if name:
        return _clip(" ".join(name.split()), LABEL_CHARS), "name"
    origin = getattr(session, "origin", None)
    task = origin.get("task") if isinstance(origin, dict) else None
    if isinstance(task, str):
        for line in task.splitlines():
            if line.strip():
                return _clip(" ".join(line.split()), LABEL_CHARS), "task"
    label = str(getattr(session, "label", None) or "").strip()
    if label:
        return _clip(label, LABEL_CHARS), "label"
    key = str(getattr(session, "session_key", "") or "")
    return _clip(key.rsplit(":", 1)[-1] or key, LABEL_CHARS), "key"


def child_state(session: Any, tasks: list[Any], first_start: int | None = None) -> dict[str, Any]:
    """Status and run times from the child's task rows (oldest first).

    The one derivation of a child's state: the session tree (``sessions.children``)
    and the inbox (``activity_inbox``) both read it.

    *first_start* is the earliest task start of the child over all its task
    rows (*tasks* may be only the newest ones). A finished child's run spans
    its first start to its latest turn's end, so it includes idle time
    between follow-up turns.
    """
    statuses = [str(_enum_value(getattr(t, "status", None)) or "") for t in tasks]
    active = [t for t, s in zip(tasks, statuses, strict=True) if s in {"queued", "running"}]
    running = [t for t in active if _enum_value(getattr(t, "status", None)) == "running"]
    current = running[-1] if running else (active[-1] if active else (tasks[-1] if tasks else None))
    if current is not None:
        task_status = str(_enum_value(getattr(current, "status", None)) or "")
        status = _TASK_STATES.get(task_status, _UNKNOWN_STATE)
        started = [t.started_at for t in tasks if getattr(t, "started_at", None) is not None]
        if first_start is not None:
            started.append(first_start)
        started_at = min(started) if started else None
        ended_at = getattr(current, "finished_at", None) if status in _TERMINAL else None
        return {
            "status": status,
            "task_status": task_status or None,
            "task_id": getattr(current, "task_id", None),
            "terminal_reason": getattr(current, "terminal_reason", None),
            "started_at": started_at,
            "ended_at": ended_at,
        }
    session_status = str(_enum_value(getattr(session, "status", None)) or "")
    status = _SESSION_STATES.get(session_status, _UNKNOWN_STATE)
    return {
        "status": status,
        # The raw session status when it is not one of the known ones.
        "task_status": session_status or None if session_status not in _SESSION_STATES else None,
        "task_id": None,
        "terminal_reason": None,
        "started_at": getattr(session, "started_at", None),
        "ended_at": getattr(session, "ended_at", None) if status in _TERMINAL else None,
    }


def _usage(session: Any) -> dict[str, Any] | None:
    input_tokens = int(getattr(session, "input_tokens", 0) or 0)
    output_tokens = int(getattr(session, "output_tokens", 0) or 0)
    total_tokens = int(getattr(session, "total_tokens", 0) or 0)
    cost = float(getattr(session, "total_cost_usd", 0.0) or 0.0)
    if not (input_tokens or output_tokens or total_tokens or cost):
        return None
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "total_tokens": total_tokens or input_tokens + output_tokens,
        "cost_usd": cost,
    }


def _agent_name(ctx: RpcContext, agent_id: str) -> str | None:
    """The agent's display name, as ``agents.list`` shows it (``None`` if unknown)."""
    getter = getattr(getattr(ctx, "agent_registry", None), "get_agent_name", None)
    if not callable(getter):
        return None
    try:
        name = getter(agent_id)
    except Exception:  # noqa: BLE001 - a name is decoration, never a failure
        return None
    return name if isinstance(name, str) and name else None


def _duration_ms(state: dict[str, Any], now_ms: int) -> int | None:
    started = state.get("started_at")
    if not isinstance(started, int):
        return None
    ended = state.get("ended_at")
    return max(0, (ended if isinstance(ended, int) else now_ms) - started)


def child_row(
    ctx: RpcContext,
    session: Any,
    tasks: list[Any],
    *,
    first_start: int | None = None,
    now_ms: int | None = None,
) -> dict[str, Any]:
    key = str(getattr(session, "session_key", "") or "")
    agent_id = str(getattr(session, "agent_id", None) or "main")
    origin = getattr(session, "origin", None)
    origin = origin if isinstance(origin, dict) else {}
    runtime = str(origin.get("kind") or ("acp" if ":acp:" in key else "subagent"))
    label, label_source = child_label(session)
    row: dict[str, Any] = {
        "key": key,
        "agent_id": agent_id,
        "agent_name": _agent_name(ctx, agent_id),
        "runtime": runtime,
        "label": label,
        "label_source": label_source,
        "created_at": getattr(session, "created_at", None),
        "model": _session_turn_model(ctx, session, agent_id),
        "usage": _usage(session),
        "spawn_depth": int(getattr(session, "spawn_depth", 0) or 0),
        "parent_task_id": origin.get("parent_task_id"),
        # Whether it still takes messages; ``status`` is only how its run ended.
        "lifecycle": str(getattr(session, "lifecycle", None) or "open"),
    }
    if runtime == "acp":
        row["acp_agent"] = origin.get("agent_id")
    # Tool calls the child was refused (``tools.refusals``): its status alone
    # reads "done" for work that did not happen.
    blocked = origin.get("blocked_tools")
    if isinstance(blocked, list) and blocked:
        row["blocked_tools"] = [
            {"tool": str(item.get("tool")), "reason": str(item.get("reason") or "")}
            for item in blocked
            if isinstance(item, dict) and item.get("tool")
        ]
    note = status_note_of(origin)
    if note is not None:
        # The child's own progress note (``set_status``): display data only.
        row["status_note"] = note
    attempt = attempt_fields(origin)
    if attempt:
        row.update(attempt)
    state = child_state(session, tasks, first_start)
    row.update(state)
    row["duration_ms"] = _duration_ms(state, int(time.time() * 1000) if now_ms is None else now_ms)
    return row


async def _first_task_starts(storage: Any, keys: list[str]) -> dict[str, int]:
    """Earliest task start per child over every task row, when the storage can say."""
    query = getattr(storage, "first_agent_task_starts", None)
    if not callable(query) or not keys:
        return {}
    try:
        return dict(await query(keys))
    except Exception:  # noqa: BLE001 - fall back to the rows already read
        return {}


async def _page_children(storage: Any, key: str, limit: int, offset: int) -> tuple[list, int]:
    """``(children in spawn order for the page, total children)``."""
    ordered = getattr(storage, "list_child_sessions", None)
    counter = getattr(storage, "count_child_sessions", None)
    if callable(ordered) and callable(counter):
        rows = list(await ordered(key, limit=limit, offset=offset))
        return rows, int(await counter(key))
    # A storage without the ordered query: read every child (paged by the
    # filter it does have), then order here.
    found: dict[str, Any] = {}
    page = 0
    while True:
        rows = list(
            await storage.list_sessions(
                spawned_by=key, limit=_FALLBACK_PAGE, offset=page * _FALLBACK_PAGE
            )
        )
        for row in rows:
            found.setdefault(str(getattr(row, "session_key", "")), row)
        if len(rows) < _FALLBACK_PAGE:
            break
        page += 1
    every = sorted(
        found.values(),
        key=lambda s: (int(getattr(s, "created_at", 0) or 0), str(s.session_key)),
    )
    return every[offset : offset + limit], len(every)


def _bounded(params: dict, name: str, default: int, *, minimum: int, maximum: int) -> int:
    value = params.get(name, default)
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"params.{name} must be an integer >= {minimum}")
    return min(int(value), maximum)


@_d.method("sessions.children", CONTROL_ONLY)
async def _handle_sessions_children(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """The children one session spawned, in spawn order.

    Params: ``key`` (the parent); ``limit`` (default 100, at most 500);
    ``offset`` (default 0). Answer: ``{key, children, count, total, offset,
    has_more, ts}``.
    """
    key = _require_key(params)
    params = require_params_dict(params)
    await authorize_session_read(ctx, key)
    limit = _bounded(params, "limit", DEFAULT_LIMIT, minimum=1, maximum=MAX_LIMIT)
    offset = _bounded(params, "offset", 0, minimum=0, maximum=1_000_000)
    now_ms = int(time.time() * 1000)
    storage = get_session_storage(ctx.session_manager)
    if storage is None:
        raise RpcHandlerError(ErrorCode.UNAVAILABLE, "Session storage is not available")
    if await storage.get_session(key) is None:
        raise RpcHandlerError(
            ErrorCode.NOT_FOUND,
            f"Session not found: {key}",
            details={"code": "session.not_found"},
        )
    sessions, total = await _page_children(storage, key, limit, offset)
    keys = [canonicalize_session_key(s.session_key) for s in sessions]
    tasks_by_key = await _list_task_rows_by_session(ctx, storage, keys)
    first_starts = await _first_task_starts(storage, keys)
    children = []
    for session in sessions:
        tasks = sorted(
            tasks_by_key.get(canonicalize_session_key(session.session_key), []),
            key=lambda t: (int(getattr(t, "created_at", 0) or 0), str(getattr(t, "task_id", ""))),
        )
        children.append(
            child_row(
                ctx,
                session,
                tasks,
                first_start=first_starts.get(canonicalize_session_key(session.session_key)),
                now_ms=now_ms,
            )
        )
    return {
        "key": key,
        "children": children,
        "count": len(children),
        "total": total,
        "offset": offset,
        "has_more": offset + len(children) < total,
        "ts": now_ms,
    }
