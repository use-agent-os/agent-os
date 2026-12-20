"""``activity.inbox`` / ``activity.mark_read``, ``activity.timeline`` and
``sessions.diff_notes.get`` / ``.set``.

The "needs you" inbox (:mod:`agentos.gateway.activity_inbox`), the activity
timeline (:mod:`agentos.gateway.activity_timeline`) and the operator's line
notes on a session's changes. All are the operator's own view: an agent's
connection is refused (``activity.operator_required``,
``sessions.operator_required``), whichever way the gateway recognized it.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

import structlog

from agentos.gateway import activity_inbox, activity_timeline
from agentos.gateway.rpc.registry import (
    RpcContext,
    RpcHandlerError,
    get_dispatcher,
    require_params_dict,
)
from agentos.gateway.session_services import get_session_storage

log = structlog.get_logger(__name__)

_d = get_dispatcher()

#: ``sessions.diff_notes.changed``: another client wrote a session's notes.
DIFF_NOTES_CHANGED = "sessions.diff_notes.changed"
MAX_NOTES = 200
MAX_NOTE_TEXT = 4000
MAX_PATH_CHARS = 1024
MAX_ANCHOR_LINES = 50
MAX_ANCHOR_LINE_CHARS = 1000
MAX_NOTE_ID_CHARS = 64
#: How many sessions may hold notes at once; a session that has notes can always change them.
MAX_NOTED_SESSIONS = 1000
#: A note's path is one line of the message "Send notes" puts in the session, shown
#: as written: no line breaks, control characters or bidi controls that reorder it.
_CONTROL = re.compile(
    r"[\x00-\x1f\x7f-\x9f\u2028\u2029\u200e\u200f\u061c\u202a-\u202e\u2066-\u2069]"
)


def _refuse_agent(ctx: RpcContext, code: str, what: str) -> None:
    from agentos.gateway.agent_surface import recognized_agent

    binding = recognized_agent(ctx)
    if binding is not None:
        raise RpcHandlerError(code, what, details=binding.to_dict())


def _storage(ctx: RpcContext) -> Any:
    return get_session_storage(getattr(ctx, "session_manager", None))


@_d.method("activity.inbox")
async def _handle_activity_inbox(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """What waits on the operator, newest first (see :mod:`agentos.gateway.activity_inbox`).

    ``limit`` (default 100, at most 200); ``includeRead`` lists read items too
    (``read: true``). ``needsYou`` counts the items that wait for an answer,
    ``unread`` the rest that are not read.
    """
    _refuse_agent(ctx, "activity.operator_required", "The inbox is the gateway owner's.")
    params = params if isinstance(params, dict) else {}
    try:
        limit = int(params.get("limit", activity_inbox.DEFAULT_LIMIT))
    except (TypeError, ValueError):
        limit = activity_inbox.DEFAULT_LIMIT
    limit = max(1, min(limit, activity_inbox.MAX_LIMIT))
    return await activity_inbox.build_inbox(
        storage=_storage(ctx),
        scheduler=getattr(ctx, "cron_scheduler", None),
        limit=limit,
        include_read=params.get("includeRead") is True,
    )


@_d.method("activity.mark_read")
async def _handle_activity_mark_read(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Mark inbox items read for every client: ``ids`` (at most 200) or ``all: true``.

    ``all`` marks every unread item that came in up to ``before`` (epoch ms,
    default now; a client sends the ``now`` of the inbox it showed), not only
    the ones a page lists.

    Approvals and questions wait for an answer and leave the inbox when
    answered: naming one is refused (``activity.needs_input``, the ids in
    ``details.ids``); ``all`` skips them.
    """
    _refuse_agent(ctx, "activity.operator_required", "The inbox is the gateway owner's.")
    params = params if isinstance(params, dict) else {}
    storage = _storage(ctx)
    if storage is None or not callable(getattr(storage, "mark_activity_read", None)):
        raise RpcHandlerError("activity.storage_unsupported", "No gateway database")
    all_items = params.get("all") is True
    ids = params.get("ids")
    before = params.get("before")
    if before is not None and (isinstance(before, bool) or not isinstance(before, int)):
        raise ValueError("params.before is a time in epoch milliseconds")
    if not all_items:
        if not isinstance(ids, list) or not ids:
            raise ValueError("params.ids (a list of item ids) or params.all is required")
        if len(ids) > activity_inbox.MAX_MARK_IDS:
            raise ValueError(f"At most {activity_inbox.MAX_MARK_IDS} ids at a time")
        if not all(
            isinstance(i, str) and 0 < len(i) <= activity_inbox.MAX_ITEM_ID_CHARS for i in ids
        ):
            raise ValueError("Every id is a non-empty string")
    try:
        return await activity_inbox.mark_read(
            storage=storage,
            scheduler=getattr(ctx, "cron_scheduler", None),
            ids=ids if not all_items else None,
            all_items=all_items,
            before_ms=before if all_items else None,
        )
    except activity_inbox.NeedsInputError as exc:
        raise RpcHandlerError(
            "activity.needs_input", str(exc), details={"ids": exc.ids[:20]}
        ) from exc


MAX_SESSION_KEY_CHARS = 512


def _require_control(ctx: RpcContext) -> None:
    """Refuse a connection the gateway admitted on another surface than Control.

    The dispatcher already refuses one (the method is Control-only); this holds
    the same line for a handler reached another way.
    """
    from agentos.gateway.access import ConnectionSurface
    from agentos.gateway.protocol import ErrorCode

    access = getattr(ctx, "access", None)
    if access is None:
        return  # called in-process, not over a connection
    if not getattr(access, "admitted", False) or access.surface is not ConnectionSurface.CONTROL:
        raise RpcHandlerError(
            ErrorCode.FORBIDDEN,
            "The activity timeline is only readable from the control surface.",
            details={"code": "activity.read_forbidden", "reason": "surface"},
        )


def _known_tool(ctx: RpcContext) -> activity_timeline.KnownTool:
    """Whether a name is a tool the gateway registered (built-in, MCP, plugin)."""
    registry = getattr(ctx, "tool_registry", None)
    if registry is None:
        from agentos.tools.registry import get_default_registry

        registry = get_default_registry()
    getter = getattr(registry, "get", None)
    if not callable(getter):
        return lambda _name: False
    return lambda name: getter(name) is not None


@_d.method("activity.timeline")
async def _handle_activity_timeline(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """What happened, the latest first (see :mod:`agentos.gateway.activity_timeline`).

    ``sessionKey`` lists one session's turns, tool calls, children,
    compactions, errors and pending approvals; without it, every session's
    turns, child runs, errors and pending approvals. ``kinds`` narrows the
    kinds; ``limit`` (default 100, at most 200); ``before`` is the
    ``nextCursor`` of the previous page, an opaque string (pass the same
    ``sessionKey`` and ``kinds`` with it). A tool is named only when the
    name the model called is an identifier and a tool this gateway
    registered. An agent's connection is refused
    (``activity.operator_required``); one session's view also goes through
    the session read check (``authorize_session_read``).
    """
    _refuse_agent(
        ctx, "activity.operator_required", "The activity timeline is the gateway owner's."
    )
    params = params if isinstance(params, dict) else {}
    raw_key = params.get("sessionKey")
    if raw_key is not None and (
        not isinstance(raw_key, str) or not raw_key.strip() or len(raw_key) > MAX_SESSION_KEY_CHARS
    ):
        raise ValueError("params.sessionKey is a session key")
    raw_limit = params.get("limit")
    if raw_limit is None:
        raw_limit = activity_timeline.DEFAULT_LIMIT
    if isinstance(raw_limit, bool) or not isinstance(raw_limit, int):
        raise ValueError("params.limit is a whole number")
    if not 1 <= raw_limit <= activity_timeline.MAX_LIMIT:
        raise ValueError(f"params.limit is between 1 and {activity_timeline.MAX_LIMIT}")
    before = params.get("before")
    if before is not None and not isinstance(before, str):
        raise ValueError("params.before is the nextCursor of the previous page")
    kinds = activity_timeline.kinds_param(params.get("kinds"), runtime=raw_key is None)
    storage = _storage(ctx)
    known_tool = _known_tool(ctx)
    if raw_key is not None:
        from agentos.gateway.session_read_access import authorize_session_read
        from agentos.session.keys import canonicalize_session_key

        key = canonicalize_session_key(raw_key.strip())
        await authorize_session_read(ctx, key)
        if storage is None or not callable(getattr(storage, "timeline_session_tasks", None)):
            raise RpcHandlerError("activity.storage_unsupported", "No gateway database")
        return await activity_timeline.session_timeline(
            storage=storage,
            session_key=key,
            kinds=kinds,
            before=before,
            limit=raw_limit,
            known_tool=known_tool,
        )
    _require_control(ctx)
    if storage is not None and not callable(getattr(storage, "timeline_recent_tasks", None)):
        storage = None
    return await activity_timeline.runtime_timeline(
        storage=storage, kinds=kinds, before=before, limit=raw_limit, known_tool=known_tool
    )


# ── Line notes on a session's changes ──────────────────────────────────────


def _int(value: Any, *, minimum: int = 0) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        return None
    return int(value)


def _note(raw: Any, index: int) -> dict[str, Any]:
    """One note as stored; a malformed note is refused (``ValueError``)."""
    where = f"params.notes[{index}]"
    if not isinstance(raw, dict):
        raise ValueError(f"{where} is an object")
    note_id = raw.get("id")
    if not isinstance(note_id, str) or not 0 < len(note_id) <= MAX_NOTE_ID_CHARS:
        raise ValueError(f"{where}.id is a short string")
    path = raw.get("path")
    if not isinstance(path, str) or not 0 < len(path) <= MAX_PATH_CHARS:
        raise ValueError(f"{where}.path is a file path")
    if _CONTROL.search(path):
        raise ValueError(f"{where}.path has no line breaks, control or bidi characters")
    side = raw.get("side", "new")
    if side not in ("new", "old"):
        raise ValueError(f"{where}.side is new or old")
    start = _int(raw.get("start"), minimum=1)
    end = _int(raw.get("end"), minimum=1)
    if start is None or end is None or end < start:
        raise ValueError(f"{where}.start and .end are line numbers, start first")
    text = raw.get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_NOTE_TEXT:
        raise ValueError(f"{where}.text is 1 to {MAX_NOTE_TEXT} characters")
    anchor = raw.get("anchor")
    if not isinstance(anchor, dict):
        raise ValueError(f"{where}.anchor is an object")
    lines = anchor.get("lines")
    if (
        not isinstance(lines, list)
        or not 0 < len(lines) <= MAX_ANCHOR_LINES
        or not all(isinstance(line, str) and len(line) <= MAX_ANCHOR_LINE_CHARS for line in lines)
    ):
        raise ValueError(f"{where}.anchor.lines is a list of up to {MAX_ANCHOR_LINES} lines")
    stored_anchor: dict[str, Any] = {"lines": lines}
    hunk = anchor.get("hunk")
    if isinstance(hunk, str):
        hunk = hunk.replace("\r", "")
        if len(hunk) <= MAX_ANCHOR_LINE_CHARS and not _CONTROL.search(hunk):
            stored_anchor["hunk"] = hunk
    note: dict[str, Any] = {
        "id": note_id,
        "path": path,
        "side": side,
        "start": start,
        "end": end,
        "text": text,
        "anchor": stored_anchor,
        "resolved": raw.get("resolved") is True,
        "createdAt": _int(raw.get("createdAt")) or 0,
    }
    for key in ("updatedAt", "sentAt"):
        value = _int(raw.get(key))
        if value is not None:
            note[key] = value
    return note


async def _broadcast_notes_changed(session_key: str, updated_at: int, conn_id: str | None) -> None:
    from agentos.gateway.websocket import get_registry

    payload = {"sessionKey": session_key, "updatedAt": updated_at, "by": conn_id or ""}
    try:
        await get_registry().broadcast_control(DIFF_NOTES_CHANGED, payload)
    except Exception:
        log.debug("diff_notes.broadcast_failed", exc_info=True)


def _session_key(params: dict | None) -> str:
    key = (params or {}).get("sessionKey") if isinstance(params, dict) else None
    if not isinstance(key, str) or not key.strip():
        raise ValueError("params.sessionKey is required")
    return key.strip()


@_d.method("sessions.diff_notes.get")
async def _handle_diff_notes_get(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """The operator's line notes on a session's changes (``notes``, ``updatedAt``)."""
    _refuse_agent(ctx, "sessions.operator_required", "Diff notes are the gateway owner's.")
    key = _session_key(params)
    storage = _storage(ctx)
    if storage is None or not callable(getattr(storage, "get_diff_notes", None)):
        return {"sessionKey": key, "notes": [], "updatedAt": 0}
    stored = await storage.get_diff_notes(key)
    if stored is None:
        return {"sessionKey": key, "notes": [], "updatedAt": 0}
    text, updated_at = stored
    try:
        notes = json.loads(text)
    except ValueError:
        notes = []
    return {
        "sessionKey": key,
        "notes": notes if isinstance(notes, list) else [],
        "updatedAt": updated_at,
    }


@_d.method("sessions.diff_notes.set")
async def _handle_diff_notes_set(params: dict | None, ctx: RpcContext) -> dict[str, Any]:
    """Replace a session's line notes (at most 200).

    ``baseUpdatedAt`` is the ``updatedAt`` the client last read (``0``: none
    yet): when another client wrote since, nothing is written and the call is
    refused (``sessions.diff_notes_conflict``, with the stored ``notes`` and
    ``updatedAt`` in ``details``) so the client merges and writes again. The
    check and the write are one statement, so of two writers on the same base
    one wins and the other is told. Other clients get
    ``sessions.diff_notes.changed``. Notes for a new session are refused
    (``sessions.diff_notes_full``) once 1000 sessions hold notes.

    A browser's passkey session must sign this request: the notes become the
    operator's own message when sent (``device_classes``).
    """
    _refuse_agent(ctx, "sessions.operator_required", "Diff notes are the gateway owner's.")
    key = _session_key(params)
    params = require_params_dict(params)
    raw = params.get("notes")
    if not isinstance(raw, list):
        raise ValueError("params.notes is a list")
    if len(raw) > MAX_NOTES:
        raise ValueError(f"At most {MAX_NOTES} notes per session")
    notes = [_note(item, i) for i, item in enumerate(raw)]
    if len({note["id"] for note in notes}) != len(notes):
        raise ValueError("Every note has its own id")
    storage = _storage(ctx)
    if storage is None or not callable(getattr(storage, "set_diff_notes", None)):
        raise RpcHandlerError("sessions.storage_unsupported", "No gateway database")
    raw_base = params.get("baseUpdatedAt")
    base = None if raw_base is None else _int(raw_base)
    if raw_base is not None and base is None:
        raise ValueError("params.baseUpdatedAt is the updatedAt last read")
    now = int(time.time() * 1000)
    updated_at = now if base is None else max(now, base + 1)
    outcome = await storage.set_diff_notes(
        key,
        json.dumps(notes, ensure_ascii=False),
        updated_at,
        base_updated_at=base,
        max_sessions=MAX_NOTED_SESSIONS,
    )
    if outcome == "full":
        raise RpcHandlerError(
            "sessions.diff_notes_full",
            f"{MAX_NOTED_SESSIONS} sessions already hold notes; resolve or delete some first",
        )
    if outcome == "conflict":
        current = await _handle_diff_notes_get({"sessionKey": key}, ctx)
        raise RpcHandlerError(
            "sessions.diff_notes_conflict",
            "Another client changed these notes; read them again",
            details={"updatedAt": current["updatedAt"], "notes": current["notes"]},
        )
    await _broadcast_notes_changed(key, updated_at, getattr(ctx, "conn_id", None))
    return {"sessionKey": key, "notes": notes, "updatedAt": updated_at}


__all__ = ["DIFF_NOTES_CHANGED"]
