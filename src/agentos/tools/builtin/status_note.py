"""``set_status``: a child session's short progress note for the people watching.

A subagent (a team member included) says what it is doing -- ``phase`` one of
``working`` / ``blocked`` / ``in_review`` / ``done`` and a one-line ``note`` of
at most 280 characters -- without waking anyone. The note is stored on the
session row (``origin["status_note"]``), shown as plain text in the session
tree and child cards of the web console and the desktop app, and returned by
``sessions.list`` / ``sessions.children``. It never enters any transcript and
never starts a turn: the parent keeps working undisturbed. An agent sees it
only by asking: ``sessions_list`` returns it as data, labelled as the child's
own words (``STATUS_NOTE_SOURCE``), never as a message.

At most one note per session is written every :data:`MIN_INTERVAL_S` seconds;
a note set sooner replaces any note still waiting and is written when the
interval is over (the latest wins).
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import structlog

from agentos.session.keys import canonicalize_session_key, is_subagent_key
from agentos.session.status_notes import (
    MAX_NOTE_CHARS,
    PHASES,
    SET_STATUS_TOOL,
    STATUS_NOTE_ORIGIN_KEY,
    clean_note,
)
from agentos.tools.registry import tool
from agentos.tools.types import ToolError, current_tool_context

log = structlog.get_logger(__name__)

MIN_INTERVAL_S = 10.0

EventEmitter = Callable[[str, str, dict[str, Any]], Awaitable[None]]

_emitter: EventEmitter | None = None
#: Monotonic clock; tests replace it.
_clock: Callable[[], float] = time.monotonic


@dataclass
class _Lane:
    """One session's rate limit: when it last wrote, and the note still waiting."""

    last_write: float | None = None
    pending: dict[str, Any] | None = None
    flush: asyncio.TimerHandle | None = None


_lanes: dict[str, _Lane] = {}
_LANES_MAX = 2048


def set_status_note_emitter(emitter: EventEmitter | None) -> None:
    """Install the gateway's event emitter (``sessions.changed`` for the UIs)."""
    global _emitter
    _emitter = emitter


async def _write(session_key: str, value: dict[str, Any]) -> None:
    from agentos.tools.builtin.sessions import _get_session_manager
    from agentos.tools.builtin.spawn_retry import write_origin_key

    mgr = _get_session_manager()
    await write_origin_key(mgr, session_key, STATUS_NOTE_ORIGIN_KEY, value)
    if _emitter is None:
        return
    parent: str | None = None
    try:
        row = await mgr.get_session(session_key)
        parent = getattr(row, "spawned_by", None) or getattr(row, "parent_session_key", None)
    except Exception:  # noqa: BLE001 - the event goes out without it
        parent = None
    from agentos.gateway.session_events import build_sessions_changed_payload

    try:
        await _emitter(
            session_key,
            "sessions.changed",
            build_sessions_changed_payload(
                session_key,
                "status_note",
                parent_session_key=parent if isinstance(parent, str) and parent else None,
                status_note=value,
            ),
        )
    except Exception:  # noqa: BLE001 - the note is stored; a client refresh shows it
        log.warning("status_note.emit_failed", session_key=session_key, exc_info=True)


async def flush_pending(session_key: str) -> bool:
    """Write *session_key*'s waiting note now; ``False`` when none waits."""
    lane = _lanes.get(session_key)
    if lane is None or lane.pending is None:
        return False
    value, lane.pending = lane.pending, None
    if lane.flush is not None:
        lane.flush.cancel()
        lane.flush = None
    lane.last_write = _clock()
    try:
        await _write(session_key, value)
    except Exception:  # noqa: BLE001 - a lost progress note is not worth a failure
        log.warning("status_note.flush_failed", session_key=session_key, exc_info=True)
    return True


def _schedule_flush(session_key: str, lane: _Lane, delay: float) -> None:
    if lane.flush is not None:
        return
    loop = asyncio.get_running_loop()

    def _fire() -> None:
        lane.flush = None
        loop.create_task(flush_pending(session_key))

    lane.flush = loop.call_later(max(0.0, delay), _fire)


def _lane(session_key: str) -> _Lane:
    lane = _lanes.get(session_key)
    if lane is None:
        if len(_lanes) >= _LANES_MAX:
            for key in [k for k, v in _lanes.items() if v.pending is None]:
                _lanes.pop(key, None)
        lane = _lanes[session_key] = _Lane()
    return lane


def forget_session(session_key: str) -> None:
    """Drop *session_key*'s rate-limit state (and any note still waiting)."""
    lane = _lanes.pop(session_key, None)
    if lane is not None and lane.flush is not None:
        lane.flush.cancel()


@tool(
    name=SET_STATUS_TOOL,
    description=(
        "Tell the people watching what you are doing, without waking anyone: a phase "
        "(working, blocked, in_review, done) and a one-line note (max 280 characters). "
        "Shown next to this session in the session tree and child cards of the console "
        "and desktop app; never sent to your parent or anyone as a message. At most one "
        "note per 10 seconds is written; a newer note replaces one still waiting. Not a "
        "way to report results: your final answer still does that."
    ),
    params={
        "note": {
            "type": "string",
            "description": "What you are doing now, in plain words (max 280 characters).",
        },
        "phase": {
            "type": "string",
            "enum": list(PHASES),
            "description": "working | blocked | in_review | done",
        },
    },
    required=["note", "phase"],
    exposed_by_default=False,
    concurrency="parallel",
)
async def set_status(note: str, phase: str) -> str:
    import json

    ctx = current_tool_context.get()
    session_key = canonicalize_session_key(ctx.session_key if ctx is not None else None)
    if not session_key or not is_subagent_key(session_key):
        raise ToolError("set_status is only for spawned subagent sessions")
    if phase not in PHASES:
        raise ToolError(f"phase must be one of: {', '.join(PHASES)}")
    if not isinstance(note, str):
        raise ToolError("note must be a string")
    cleaned = clean_note(note)
    if len(cleaned) > MAX_NOTE_CHARS:
        raise ToolError(
            f"note is {len(cleaned)} characters; keep it to {MAX_NOTE_CHARS} (one line)"
        )
    value = {"phase": phase, "note": cleaned, "updated_at": int(time.time() * 1000)}
    lane = _lane(session_key)
    now = _clock()
    wait = 0.0 if lane.last_write is None else lane.last_write + MIN_INTERVAL_S - now
    lane.pending = value
    if wait <= 0:
        await flush_pending(session_key)
        return json.dumps({"status": "set", "phase": phase})
    _schedule_flush(session_key, lane, wait)
    return json.dumps({"status": "queued", "phase": phase, "written_in_s": round(wait, 1)})
