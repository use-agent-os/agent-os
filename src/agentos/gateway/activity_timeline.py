"""The activity timeline: what happened, in order, in one session or across the runtime.

``activity.timeline`` lists events, the latest first, built from what the
gateway already stores; there is no event store of its own:

* ``turn``: a turn started, and how it ended (``agent_tasks``).
* ``cron``: the same for a turn a schedule started (``run_kind = cron_turn``).
* ``error``: a turn that failed, with its exception class.
* ``tool``: a tool call in a turn and whether it worked, from the turn's
  transcript row (live rows and the ones compaction archived). One session's
  view only: the runtime-wide view would have to read every transcript.
* ``subagent``: a subagent or coding-agent session this session spawned; in
  the runtime-wide view, a child's run (``run_kind`` subagent or acp).
* ``compaction``: the session's transcript was compacted (counts only).
* ``approval``: a prompt that waits for the operator. Pending approvals
  (at most 200 of the view's) come first, before every other event and
  whatever their time, so a page never hides one behind older history.

An event carries no free text an agent, a tool or a person wrote: never a
message, a tool's arguments or result, a command, a path, an error message, a
session or job name. ``title`` is an identifier or nothing: the name of the
tool the model called, shown only when it is an identifier *and* a tool the
gateway has registered (``exec_command``), an exception class, a compaction
trigger. A tool name is left out for a coding-agent (ACP) session, whose
harness names steps with free-text labels, and whenever the session row cannot
be read to tell; ``ref.unnamed`` says why. ``ref`` holds ids to open (a task,
a child session, an approval) and counts.

A message steered into a running turn is part of that turn and is not listed
on its own. A turn that never started shows once, as ``phase: "queued"``.

Every read walks an existing index backwards from where the previous page
stopped and stops after a number of rows that follows ``limit``
(``SessionStorage.timeline_*``), so a page costs the same however long the
history is. The cursor (``nextCursor``, passed back as ``before``) is opaque:
it holds each source's index position, including a source the page read but
showed nothing of, so a row written after a page was read does not show up on
the pages after it. A compaction moves rows between the live and the archived
transcript: one that happens while a client pages can leave the older pages
out of order or short until the client reads them again from the top.

Sources are merged by time, after the pending approvals. A source that walked its read budget
(``MAX_READS_PER_SOURCE`` reads) without an event of the chosen kinds holds
the page back only at the time of the last row it read: events of other
sources newer than that are still listed, and the page then stops with
``truncated`` and a cursor below the rows it walked.

Resolved approvals are not listed: the queue keeps no decision time and drops
answered prompts after a day.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from functools import partial
from typing import Any

import structlog

from agentos import run_kinds

log = structlog.get_logger(__name__)

DEFAULT_LIMIT = 100
MAX_LIMIT = 200
#: How many times one page may read a source again when its rows ran out
#: of events (rows with no tool call, kinds filtered out).
MAX_READS_PER_SOURCE = 3
#: How many pending approvals one page looks at.
MAX_APPROVALS = 200
#: A cursor longer than this is not one this module wrote.
MAX_CURSOR_CHARS = 1024

KINDS = ("turn", "tool", "subagent", "cron", "compaction", "error", "approval")
#: The kinds the runtime-wide view can list.
RUNTIME_KINDS = frozenset({"turn", "subagent", "cron", "error", "approval"})

#: Shown as an event's ``title``: an identifier, never a label, a path or a sentence.
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_\-]{0,63}")
#: An id a ``ref`` may carry (task ids, approval ids).
_REF_ID = re.compile(r"[A-Za-z0-9_\-]{1,128}")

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
#: Ends that carry a cause worth an ``error`` event (a veto names its code).
_FAILED_TASK_STATUSES = frozenset({"failed", "timeout", "abandoned", "blocked"})
_LIVE_TASK_STATUSES = frozenset({"queued", "running"})
_SESSION_STATES = {
    "running": "running",
    "done": "done",
    "failed": "failed",
    "killed": "cancelled",
    "timeout": "failed",
}
#: Runs the gateway starts for itself; the runtime-wide view leaves them out.
_SYSTEM_RUN_KINDS = frozenset({run_kinds.HEARTBEAT, run_kinds.MEMORY_NUDGE})
#: An in-progress turn row (``agentos.engine.turn_progress``) has this message id prefix.
_PROGRESS_MESSAGE_PREFIX = "turn-progress-"
#: ``terminal_reason`` of a message steered into the turn that was running.
_STEERED = "steered"

#: Asks whether a tool name is one the gateway registered.
KnownTool = Callable[[str], bool]


def identifier(value: Any) -> str | None:
    """*value* when it is an identifier (see ``_IDENTIFIER``), else ``None``."""
    return value if isinstance(value, str) and _IDENTIFIER.fullmatch(value) else None


def tool_name(
    value: Any, *, labels: bool, known: KnownTool | None
) -> tuple[str | None, str | None]:
    """``(title, why it is missing)`` for a tool name the model emitted.

    Shown only for a session known not to be a coding agent's
    (``labels``), when the name is an identifier and, when *known* is given, a
    tool the gateway registered. The reason is ``acp`` (a coding agent, or a
    session that cannot be told apart), ``not_identifier`` or
    ``unregistered``.
    """
    if not labels:
        return None, "acp"
    name = identifier(value)
    if name is None:
        return None, "not_identifier"
    if known is not None and not known(name):
        return None, "unregistered"
    return name, None


def _ref_id(value: Any) -> str | None:
    return value if isinstance(value, str) and _REF_ID.fullmatch(value) else None


def _int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return int(value)


# ── Cursor ─────────────────────────────────────────────────────────────────

#: A position: a row's index position followed by the event's place in the row.
Position = tuple[int, ...]
_MAX_POSITION_VALUE = 2**62
#: The place that stands for "every event of this row": a source the page read
#: but showed nothing of is kept at its newest row with this place.
_ALL_PLACES = _MAX_POSITION_VALUE - 1


class CursorError(ValueError):
    """A ``before`` that is not a cursor this view wrote."""

    def __init__(self) -> None:
        super().__init__("params.before is not a cursor activity.timeline returned")


@dataclass
class Cursor:
    """Where each source stopped: a position, or ``None`` once it has nothing older."""

    view: str
    positions: dict[str, Position | None] = field(default_factory=dict)


def encode_cursor(cursor: Cursor) -> str:
    body = {
        "v": 1,
        "w": cursor.view,
        "p": {
            name: (list(pos) if pos is not None else 0)
            for name, pos in sorted(cursor.positions.items())
        },
    }
    raw = json.dumps(body, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(text: Any, *, view: str, sources: dict[str, int]) -> Cursor:
    """The cursor *text* names, checked field by field; anything else is ``CursorError``.

    *sources* maps each source this view reads to the length of its positions.
    """
    if not isinstance(text, str) or not 0 < len(text) <= MAX_CURSOR_CHARS:
        raise CursorError()
    try:
        raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
        body = json.loads(raw)
    except (binascii.Error, ValueError, UnicodeDecodeError):
        raise CursorError() from None
    if not isinstance(body, dict) or set(body) != {"v", "w", "p"}:
        raise CursorError()
    if body["v"] != 1 or body["w"] != view or not isinstance(body["p"], dict):
        raise CursorError()
    positions: dict[str, Position | None] = {}
    for name, value in body["p"].items():
        size = sources.get(name)
        if size is None:
            raise CursorError()
        if value == 0 and not isinstance(value, bool):
            positions[name] = None
            continue
        if (
            not isinstance(value, list)
            or len(value) != size
            or not all(
                isinstance(v, int) and not isinstance(v, bool) and 0 <= v < _MAX_POSITION_VALUE
                for v in value
            )
        ):
            raise CursorError()
        positions[name] = tuple(value)
    return Cursor(view=view, positions=positions)


# ── Events ─────────────────────────────────────────────────────────────────


@dataclass
class _Event:
    pos: Position
    payload: dict[str, Any]
    #: A pending approval's tool name, shown as its title once its session is
    #: known not to be a coding-agent session.
    label: str | None = None

    @property
    def order(self) -> tuple[int, str]:
        return (int(self.payload["ts"]), str(self.payload["id"]))


def _event(
    *,
    event_id: str,
    ts: Any,
    kind: str,
    session_key: str | None,
    state: str,
    title: str | None = None,
    ref: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "id": event_id,
        "ts": int(ts or 0),
        "kind": kind,
        "sessionKey": session_key,
        "title": title,
        "state": state,
        "ref": {k: v for k, v in (ref or {}).items() if v is not None},
    }


def _task_kind(run_kind: str) -> str:
    if run_kind == run_kinds.CRON_TURN:
        return "cron"
    return "turn"


def _error_title(row: dict[str, Any]) -> str | None:
    return identifier(row.get("error_class")) or identifier(row.get("terminal_reason"))


def _task_events(row: dict[str, Any], kinds: frozenset[str]) -> list[tuple[int, dict[str, Any]]]:
    """One session's events of a task row, as ``(place in row, event)``.

    A turn that ran: its start (0), its end (1) and, when it failed, an error
    (2). A turn that never started: one ``queued`` event (0) and its error. A
    message steered into a running turn: nothing (it is part of that turn).
    """
    task_id = _ref_id(row.get("task_id"))
    if task_id is None or row.get("terminal_reason") == _STEERED:
        return []
    status = str(row.get("status") or "")
    run_kind = str(row.get("run_kind") or "")
    kind = _task_kind(run_kind)
    state = _TASK_STATES.get(status, "unknown")
    key = row.get("session_key")
    created = _int(row.get("created_at")) or 0
    started = _int(row.get("started_at"))
    finished = _int(row.get("finished_at"))
    live = status in _LIVE_TASK_STATUSES
    ended = finished or _int(row.get("updated_at")) or started or created
    ref = {"taskId": task_id, "runKind": identifier(run_kind)}
    out: list[tuple[int, dict[str, Any]]] = []
    if kind in kinds:
        if started is None:
            out.append(
                (
                    0,
                    _event(
                        event_id=f"{kind}:{task_id}:queued",
                        ts=created,
                        kind=kind,
                        session_key=key,
                        state=state,
                        ref={**ref, "phase": "queued"},
                    ),
                )
            )
        else:
            out.append(
                (
                    0,
                    _event(
                        event_id=f"{kind}:{task_id}:start",
                        ts=started,
                        kind=kind,
                        session_key=key,
                        state=state,
                        ref={**ref, "phase": "start"},
                    ),
                )
            )
            if not live:
                out.append(
                    (
                        1,
                        _event(
                            event_id=f"{kind}:{task_id}:end",
                            ts=ended,
                            kind=kind,
                            session_key=key,
                            state=state,
                            ref={**ref, "phase": "end", "durationMs": max(0, ended - started)},
                        ),
                    )
                )
    if status in _FAILED_TASK_STATUSES and "error" in kinds:
        out.append(
            (
                2,
                _event(
                    event_id=f"error:{task_id}",
                    ts=ended,
                    kind="error",
                    session_key=key,
                    state="failed",
                    title=_error_title(row),
                    ref=ref,
                ),
            )
        )
    return out


def _runtime_task_events(
    row: dict[str, Any], kinds: frozenset[str]
) -> list[tuple[int, dict[str, Any]]]:
    """A task row's events across the runtime: one at its last change, and its error."""
    task_id = _ref_id(row.get("task_id"))
    run_kind = str(row.get("run_kind") or "")
    if task_id is None or run_kind in _SYSTEM_RUN_KINDS or row.get("terminal_reason") == _STEERED:
        return []
    status = str(row.get("status") or "")
    if run_kind in run_kinds.CHILD_RUN_KINDS:
        kind = "subagent"
    else:
        kind = _task_kind(run_kind)
    state = _TASK_STATES.get(status, "unknown")
    key = row.get("session_key")
    ts = _int(row.get("updated_at")) or 0
    started = _int(row.get("started_at"))
    finished = _int(row.get("finished_at"))
    ref = {
        "taskId": task_id,
        "runKind": identifier(run_kind),
        "agentId": identifier(row.get("agent_id")),
        "childKind": "acp" if run_kind == run_kinds.ACP else None,
    }
    out: list[tuple[int, dict[str, Any]]] = []
    if kind in kinds:
        duration = max(0, finished - started) if finished and started else None
        if started is None:
            phase = "queued"
        else:
            phase = "end" if status not in _LIVE_TASK_STATUSES else "start"
        out.append(
            (
                0,
                _event(
                    event_id=f"task:{task_id}",
                    ts=ts,
                    kind=kind,
                    session_key=key,
                    state=state,
                    ref={
                        **ref,
                        "phase": phase,
                        "durationMs": duration,
                    },
                ),
            )
        )
    if status in _FAILED_TASK_STATUSES and "error" in kinds:
        out.append(
            (
                1,
                _event(
                    event_id=f"error:{task_id}",
                    ts=ts,
                    kind="error",
                    session_key=key,
                    state="failed",
                    title=_error_title(row),
                    ref=ref,
                ),
            )
        )
    return out


def _tool_events(
    row: dict[str, Any],
    *,
    session_key: str,
    labels: bool,
    archived: bool,
    known: KnownTool | None = None,
    running_since: int | None = None,
) -> list[tuple[int, dict[str, Any]]]:
    """A transcript row's tool calls: the tool's name (see :func:`tool_name`) and how it went.

    Reads only each segment's type, id, name and error flag: never its
    ``input`` or ``result``. A call with no result is ``running`` only in the
    in-progress row of the turn that runs now (written since *running_since*,
    the start of the session's running task); any other is ``unknown``: its
    turn ended, or was cut off, before the result was written.
    """
    if row.get("role") != "assistant":
        return []
    segments = row.get("tool_calls")
    if not isinstance(segments, list):
        return []
    results: dict[str, bool] = {}
    for segment in segments:
        if isinstance(segment, dict) and segment.get("type") == "tool_result":
            results[str(segment.get("tool_use_id") or "")] = segment.get("is_error") is True
    created = _int(row.get("created_at")) or 0
    live = (
        str(row.get("message_id") or "").startswith(_PROGRESS_MESSAGE_PREFIX)
        and running_since is not None
        and created >= running_since
    )
    row_id = int(row["id"])
    prefix = f"tool:a{row_id}" if archived else f"tool:{row_id}"
    out: list[tuple[int, dict[str, Any]]] = []
    calls = [s for s in segments if isinstance(s, dict) and s.get("type") == "tool_use"]
    for index, segment in enumerate(calls):
        use_id = str(segment.get("tool_use_id") or "")
        if use_id and use_id in results:
            state = "failed" if results[use_id] else "done"
        else:
            state = "running" if live else "unknown"
        title, unnamed = tool_name(segment.get("name"), labels=labels, known=known)
        out.append(
            (
                index,
                _event(
                    event_id=f"{prefix}:{index}",
                    ts=created,
                    kind="tool",
                    session_key=session_key,
                    state=state,
                    title=title,
                    ref={"unnamed": unnamed},
                ),
            )
        )
    return out


def _child_event(row: dict[str, Any], parent_key: str) -> dict[str, Any]:
    child = str(row.get("session_key") or "")
    return _event(
        event_id=f"subagent:{child}",
        ts=row.get("created_at"),
        kind="subagent",
        session_key=parent_key,
        state=_SESSION_STATES.get(str(row.get("status") or ""), "unknown"),
        ref={
            "childSessionKey": child,
            "childKind": "acp" if row.get("origin_kind") == "acp" else "subagent",
            "agentId": identifier(row.get("agent_id")),
            "endedAt": _int(row.get("ended_at")),
        },
    )


def _compaction_event(row: dict[str, Any], session_key: str) -> dict[str, Any]:
    return _event(
        event_id=f"compaction:{int(row['id'])}",
        ts=row.get("created_at"),
        kind="compaction",
        session_key=session_key,
        state="done",
        title=identifier(row.get("trigger_reason")),
        ref={
            "removed": _int(row.get("removed_count")),
            "kept": _int(row.get("kept_count")),
            "tokensBefore": _int(row.get("tokens_before")),
            "tokensAfter": _int(row.get("tokens_after")),
        },
    )


# ── Sources ────────────────────────────────────────────────────────────────

#: Reads up to ``n`` rows at or before (``inclusive``) / before a row position.
RowReader = Callable[[Position | None, bool, int], Awaitable[list[dict[str, Any]]]]


@dataclass
class _Source:
    """One index walked backwards: its rows, each turned into zero or more events."""

    name: str
    #: Length of a row position (an event position adds its place in the row).
    row_size: int
    read: RowReader
    row_pos: Callable[[dict[str, Any]], Position]
    events: Callable[[dict[str, Any]], list[tuple[int, dict[str, Any]]]]
    #: A row's time, which the source's index order follows.
    row_ts: Callable[[dict[str, Any]], int] = lambda _row: 0
    buffer: list[_Event] = field(default_factory=list)
    exhausted: bool = False
    #: The last row read, and its time.
    frontier: Position | None = None
    frontier_ts: int = 0
    #: The first row read on this page.
    top_row: Position | None = None
    reads: int = 0
    consumed: Position | None = None
    #: Listed before every other source, whatever its time (pending approvals).
    pinned: bool = False

    async def fill(self, start: Position | None, n: int) -> None:
        """Read the next rows into the buffer, newest event first."""
        if self.frontier is not None:
            rows = await self.read(self.frontier, False, n)
        elif start is not None:
            rows = await self.read(start[: self.row_size], True, n)
        else:
            rows = await self.read(None, False, n)
        self.reads += 1
        if len(rows) < n:
            self.exhausted = True
        for row in rows:
            row_pos = self.row_pos(row)
            for place, payload in sorted(self.events(row), key=lambda e: e[0], reverse=True):
                pos = (*row_pos, place)
                if start is not None and pos >= start:
                    continue  # shown by an earlier page
                self.buffer.append(_Event(pos, payload))
        if rows:
            if self.top_row is None:
                self.top_row = self.row_pos(rows[0])
            self.frontier = self.row_pos(rows[-1])
            self.frontier_ts = int(self.row_ts(rows[-1]) or 0)


def _static_source(name: str, events: list[_Event]) -> _Source:
    """A source whose events are all in hand (pending approvals)."""

    async def _read(_bound: Position | None, _inclusive: bool, _n: int) -> list[dict[str, Any]]:
        return []

    source = _Source(
        name, len(events[0].pos) - 1 if events else 2, _read, lambda r: (), lambda r: []
    )
    source.buffer = sorted(events, key=lambda e: e.pos, reverse=True)
    # No ``top_row``: a pinned source is always shown first, so a page never
    # ends with its events read but none of them shown.
    source.exhausted = True
    source.reads = MAX_READS_PER_SOURCE
    source.pinned = True
    return source


async def _merge(
    sources: list[_Source], cursor: Cursor, limit: int
) -> tuple[list[dict[str, Any]], Cursor | None, bool]:
    """Up to *limit* events, the latest first, and the cursor of the next page."""
    n = limit + 1
    for source in sources:
        start = cursor.positions.get(source.name)
        if source.name in cursor.positions and start is None:
            source.exhausted = True  # an earlier page showed its oldest event
            source.buffer.clear()
            continue
        if source.reads == 0:
            await source.fill(start, n)
        elif start is not None:
            source.buffer = [e for e in source.buffer if e.pos < start]
    events: list[dict[str, Any]] = []
    truncated = False
    while len(events) < limit:
        for source in sources:
            while (
                not source.buffer and not source.exhausted and source.reads < MAX_READS_PER_SOURCE
            ):
                await source.fill(cursor.positions.get(source.name), n)
        # A source that walked its budget without an event: what it has not
        # read is older than its last row, so the others may go on down to it.
        stalled = [s for s in sources if not s.buffer and not s.exhausted]
        bound = max((s.frontier_ts for s in stalled), default=None)
        ready = [s for s in sources if s.buffer]
        if not ready:
            truncated = bool(stalled)
            break
        # What waits for the operator comes first, however old it is.
        pinned = [s for s in ready if s.pinned]
        pick = max(pinned or ready, key=lambda s: s.buffer[0].order)
        if not pick.pinned and bound is not None and pick.buffer[0].order[0] < bound:
            truncated = True
            break
        event = pick.buffer.pop(0)
        pick.consumed = event.pos
        events.append(event.payload)

    positions: dict[str, Position | None] = {}
    more = False
    for source in sources:
        start = cursor.positions.get(source.name)
        pos: Position | None
        if source.buffer:
            more = True
            if source.consumed is not None:
                pos = source.consumed
            elif start is not None:
                pos = start
            elif source.top_row is not None:
                # Read but nothing of it shown: keep it at its newest row, so
                # a row written after this page does not reach the next one.
                pos = (*source.top_row, _ALL_PLACES)
            else:
                continue
        elif source.exhausted:
            pos = None
        else:
            # Every row read so far is shown: the next page starts below them.
            pos = (*source.frontier, 0) if source.frontier is not None else start
            more = True
        positions[source.name] = pos
    if not more:
        return events, None, truncated
    return events, Cursor(view=cursor.view, positions=positions), truncated


# ── Views ──────────────────────────────────────────────────────────────────


def _approval_events(session_key: str | None, known: KnownTool | None = None) -> list[_Event]:
    """Pending approvals (of *session_key* only, when given), untitled.

    ``label`` is the tool name the title may show once the session is known
    not to be a coding agent's (see :func:`tool_name`); a coding-agent
    namespace has none.
    """
    from agentos.application.approval_queue import get_approval_queue
    from agentos.session.keys import canonicalize_session_key

    found: list[_Event] = []
    for pending in get_approval_queue().list_pending():
        if len(found) >= MAX_APPROVALS:
            break
        approval_id = _ref_id(pending.get("id"))
        namespace = identifier(pending.get("namespace"))
        if approval_id is None or namespace is None:
            continue
        raw_params = pending.get("params")
        params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}
        raw_key = params.get("sessionKey")
        key = canonicalize_session_key(raw_key) if isinstance(raw_key, str) and raw_key else None
        if session_key is not None and key != session_key:
            continue
        created = int(float(pending.get("created_at") or 0) * 1000)
        digest = int.from_bytes(
            hashlib.sha256(f"{namespace}:{approval_id}".encode()).digest()[:6], "big"
        )
        tool = params.get("toolName", params.get("pluginId"))
        found.append(
            _Event(
                (created, digest, 0),
                _event(
                    event_id=f"approval:{namespace}:{approval_id}",
                    ts=created,
                    kind="approval",
                    session_key=key,
                    state="needs_you",
                    ref={"approvalId": approval_id, "namespace": namespace},
                ),
                label=tool_name(tool, labels=not _is_acp_namespace(namespace), known=known)[0],
            )
        )
    return found


def _is_acp_namespace(namespace: str) -> bool:
    return namespace == "acp" or namespace.startswith("acp_")


async def session_timeline(
    *,
    storage: Any,
    session_key: str,
    kinds: frozenset[str],
    before: str | None,
    limit: int,
    now_ms: int | None = None,
    known_tool: KnownTool | None = None,
) -> dict[str, Any]:
    """One session's events, the latest first.

    *known_tool* tells a tool the gateway registered; without it any
    identifier is shown.
    """
    from agentos.gateway.acp_dispatch import is_acp_session
    from agentos.session.keys import canonicalize_session_key, is_acp_key

    key = canonicalize_session_key(session_key)
    view = "session"
    sizes = {"live": 2, "archived": 2, "tasks": 2, "children": 3, "compactions": 2, "approvals": 3}
    cursor = decode_cursor(before, view=view, sources=sizes) if before else Cursor(view=view)
    # The session row tells a coding-agent session apart; a row that cannot be
    # read fails the call, and a missing one shows no tool names.
    session = await storage.get_session(key)
    labels = session is not None and not is_acp_key(key) and not is_acp_session(session)
    session_id = getattr(session, "session_id", None) if session is not None else None

    sources: list[_Source] = []
    if kinds & {"turn", "cron", "error"}:

        async def _tasks(bound: Position | None, inclusive: bool, n: int) -> list[dict[str, Any]]:
            return list(
                await storage.timeline_session_tasks(
                    key, limit=n, bound=bound[0] if bound else None, inclusive=inclusive
                )
            )

        sources.append(
            _Source(
                "tasks",
                1,
                _tasks,
                lambda r: (int(r["row"]),),
                lambda r: _task_events(r, kinds),
                lambda r: int(r.get("created_at") or 0),
            )
        )
    if "tool" in kinds:
        running_since = await storage.timeline_running_since(key)
        for name, archived in (("live", False), ("archived", True)):

            def _reader(archived: bool = archived) -> RowReader:
                async def _rows(
                    bound: Position | None, inclusive: bool, n: int
                ) -> list[dict[str, Any]]:
                    return list(
                        await storage.timeline_transcript_rows(
                            key,
                            limit=n,
                            bound=bound[0] if bound else None,
                            inclusive=inclusive,
                            archived=archived,
                        )
                    )

                return _rows

            sources.append(
                _Source(
                    name,
                    1,
                    _reader(),
                    lambda r: (int(r["id"]),),
                    partial(
                        _tool_events,
                        session_key=key,
                        labels=labels,
                        archived=archived,
                        known=known_tool,
                        running_since=running_since,
                    ),
                    lambda r: int(r.get("created_at") or 0),
                )
            )
    if "subagent" in kinds:

        async def _children(
            bound: Position | None, inclusive: bool, n: int
        ) -> list[dict[str, Any]]:
            return list(
                await storage.timeline_children(
                    key,
                    limit=n,
                    bound=(bound[0], bound[1]) if bound else None,
                    inclusive=inclusive,
                )
            )

        sources.append(
            _Source(
                "children",
                2,
                _children,
                lambda r: (int(r["created_at"] or 0), int(r["row"])),
                lambda r: [(0, _child_event(r, key))],
                lambda r: int(r.get("created_at") or 0),
            )
        )
    if "compaction" in kinds and isinstance(session_id, str) and session_id:

        async def _summaries(
            bound: Position | None, inclusive: bool, n: int
        ) -> list[dict[str, Any]]:
            return list(
                await storage.timeline_summaries(
                    session_id, limit=n, bound=bound[0] if bound else None, inclusive=inclusive
                )
            )

        sources.append(
            _Source(
                "compactions",
                1,
                _summaries,
                lambda r: (int(r["id"]),),
                lambda r: [(0, _compaction_event(r, key))],
                lambda r: int(r.get("created_at") or 0),
            )
        )
    if "approval" in kinds:
        approvals = _approval_events(key, known_tool)
        for approval in approvals:
            approval.payload["title"] = approval.label if labels else None
        sources.append(_static_source("approvals", approvals))

    return await _page(sources, cursor, limit, now_ms)


async def runtime_timeline(
    *,
    storage: Any,
    kinds: frozenset[str],
    before: str | None,
    limit: int,
    now_ms: int | None = None,
    known_tool: KnownTool | None = None,
) -> dict[str, Any]:
    """Every session's turns, child runs and pending approvals, the latest change first.

    No tool or compaction events: those would need every session's transcript.
    Heartbeat and memory runs are left out.
    """
    from agentos.gateway.acp_dispatch import is_acp_session
    from agentos.session.keys import is_acp_key

    view = "runtime"
    sizes = {"tasks": 3, "approvals": 3}
    cursor = decode_cursor(before, view=view, sources=sizes) if before else Cursor(view=view)
    sources: list[_Source] = []
    if kinds & {"turn", "cron", "error", "subagent"} and storage is not None:

        async def _tasks(bound: Position | None, inclusive: bool, n: int) -> list[dict[str, Any]]:
            return list(
                await storage.timeline_recent_tasks(
                    limit=n,
                    bound=(bound[0], bound[1]) if bound else None,
                    inclusive=inclusive,
                )
            )

        sources.append(
            _Source(
                "tasks",
                2,
                _tasks,
                lambda r: (int(r["updated_at"]), int(r["row"])),
                lambda r: _runtime_task_events(r, kinds),
                lambda r: int(r.get("updated_at") or 0),
            )
        )
    if "approval" in kinds:
        approvals = _approval_events(None, known_tool)
        # A tool name is shown only for a session whose row says it is not a
        # coding-agent session; rows that cannot be read show none.
        keys = {
            approval.payload["sessionKey"]
            for approval in approvals
            if approval.label is not None
            and approval.payload["sessionKey"]
            and not is_acp_key(approval.payload["sessionKey"])
        }
        rows: dict[str, Any] = {}
        if keys and storage is not None:
            try:
                rows = dict(await storage.get_sessions_by_keys(sorted(keys)))
            except Exception:
                log.warning("activity.timeline_session_unreadable", exc_info=True)
        for approval in approvals:
            row = rows.get(approval.payload["sessionKey"] or "")
            if approval.label is not None and row is not None and not is_acp_session(row):
                approval.payload["title"] = approval.label
        sources.append(_static_source("approvals", approvals))
    return await _page(sources, cursor, limit, now_ms)


async def _page(
    sources: list[_Source], cursor: Cursor, limit: int, now_ms: int | None
) -> dict[str, Any]:
    events, next_cursor, truncated = await _merge(sources, cursor, limit)
    return {
        "events": events,
        "nextCursor": encode_cursor(next_cursor) if next_cursor is not None else None,
        "truncated": truncated,
        "now": now_ms if now_ms is not None else int(time.time() * 1000),
    }


def kinds_param(value: Any, *, runtime: bool) -> frozenset[str]:
    """The kinds asked for (every kind the view lists when none is named)."""
    allowed = RUNTIME_KINDS if runtime else frozenset(KINDS)
    if value is None:
        return allowed
    if not isinstance(value, list) or not all(isinstance(k, str) for k in value):
        raise ValueError("params.kinds is a list of event kinds")
    if not value:
        raise ValueError("params.kinds names at least one event kind (or is left out)")
    unknown = sorted(set(value) - set(KINDS))
    if unknown:
        raise ValueError(f"Unknown event kinds: {', '.join(unknown[:5])}")
    return frozenset(value) & allowed
