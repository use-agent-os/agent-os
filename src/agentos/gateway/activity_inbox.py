"""The "needs you" inbox: what waits on the operator, gathered by the gateway.

``activity.inbox`` lists, newest first:

* ``approval``: every pending approval, all namespaces, with ``onceOnly``
  (allow once or deny only) and ``needsPerson`` (no policy or mode switch
  answers it).
* ``question``: an ``ask_user`` question a session's transcript ends on.
* ``child``: a subagent or coding-harness session that ended (``done`` /
  ``failed``) and has not been read, with a short preview of its last reply.
* ``cron``: a scheduled run that failed, or one held back for a used-up
  subscription window (``deferred``), not yet read.

Approvals and questions need an answer, so they cannot be marked read: they
leave the inbox when answered. The rest are marked read with
``activity.mark_read``; read marks live in the gateway database
(``activity_reads``), so every client and device sees the same inbox.

Every text an agent wrote (a child's reply, a label, a run's error) is data
in the item, shown by the client as such; nothing here enters a session.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

import structlog

from agentos.session.activity_events import (
    ACTIVITY_CHANGED,
    add_activity_listener,
    notify_activity_changed,
)

log = structlog.get_logger(__name__)

#: Child completions and cron runs older than this are not listed.
LOOKBACK_DAYS = 7
#: Read marks older than this are forgotten (their items left the window long ago).
READ_RETENTION_DAYS = 30
DEFAULT_LIMIT = 100
MAX_LIMIT = 200
#: How many ids one ``activity.mark_read`` may name.
MAX_MARK_IDS = 200
#: How many items of each source "mark all read" reaches (the inbox lists 200).
MAX_MARK_ALL = 5000
MAX_ITEM_ID_CHARS = 600
PREVIEW_CHARS = 240
#: Sessions read for ``ask_user`` questions.
QUESTION_SESSIONS = 100
#: A burst of changes goes out as one frame.
DEBOUNCE_S = 0.25

#: Item kinds an answer clears; ``activity.mark_read`` refuses them.
NEEDS_INPUT_KINDS = frozenset({"approval", "question"})
#: Item kinds ``activity.mark_read`` accepts.
READABLE_KINDS = frozenset({"child", "cron"})

#: How a child ended, as ``child_state`` names it (failed and cancelled read as failed).
_ENDED_STATES = frozenset({"done", "failed", "cancelled"})


def item_kind(item_id: str) -> str:
    """The kind an item id names (``child:...`` -> ``child``)."""
    return item_id.split(":", 1)[0]


def _ms(value: datetime | None) -> int | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return int(value.timestamp() * 1000)


def _preview(text: Any) -> str:
    if not isinstance(text, str):
        return ""
    line = " ".join(text.split())
    return line if len(line) <= PREVIEW_CHARS else line[: PREVIEW_CHARS - 1] + "…"


def _approval_items() -> list[dict[str, Any]]:
    from agentos.application.approval_events import (
        approval_display_item,
        approval_needs_a_person,
    )
    from agentos.application.approval_queue import get_approval_queue

    queue = get_approval_queue()
    mode = queue.get_settings().mode
    items: list[dict[str, Any]] = []
    for pending in queue.list_pending():
        shown = approval_display_item(pending, mode=mode)
        params = pending.get("params") if isinstance(pending.get("params"), dict) else {}
        created = pending.get("created_at")
        items.append(
            {
                "id": f"approval:{shown['namespace']}:{shown['id']}",
                "kind": "approval",
                "state": "needs_you",
                "needsInput": True,
                "read": False,
                "createdAt": int(float(created) * 1000) if created else None,
                "sessionKey": shown.get("sessionKey") or None,
                "title": str(shown.get("title") or shown.get("toolName") or ""),
                "preview": _preview(shown.get("command")),
                "approvalId": shown["id"],
                "namespace": shown["namespace"],
                "toolName": str(shown.get("toolName") or ""),
                "onceOnly": bool(shown.get("onceOnly")),
                "needsPerson": approval_needs_a_person(params),
            }
        )
    return items


async def _question_items(storage: Any) -> list[dict[str, Any]]:
    from agentos.gateway.rpc_sessions import _QUESTION_TAIL_ENTRIES, _pending_question

    get_recent = getattr(storage, "get_recent_transcript", None)
    if not callable(get_recent):
        return []
    items: list[dict[str, Any]] = []
    for session in await storage.list_sessions(limit=QUESTION_SESSIONS):
        try:
            tail = await get_recent(session.session_id, _QUESTION_TAIL_ENTRIES)
        except Exception:
            log.warning("activity.question_tail_failed", session_key=session.session_key)
            continue
        pending = _pending_question(tail)
        if pending is None:
            continue
        questions = pending.get("questions") or []
        first = questions[0] if questions and isinstance(questions[0], dict) else {}
        marker = pending.get("toolUseId") or pending.get("askedAt") or ""
        items.append(
            {
                "id": f"question:{session.session_key}:{marker}",
                "kind": "question",
                "state": "needs_you",
                "needsInput": True,
                "read": False,
                "createdAt": pending.get("askedAt"),
                "sessionKey": session.session_key,
                "title": _preview(first.get("header") or first.get("question")),
                "preview": _preview(first.get("question")),
                "questionCount": len(questions),
            }
        )
    return items


async def _last_reply(storage: Any, session_id: str) -> str:
    get_recent = getattr(storage, "get_recent_transcript", None)
    if not callable(get_recent):
        return ""
    try:
        tail = await get_recent(session_id, 6)
    except Exception:
        return ""
    for entry in reversed(tail):
        if entry.role == "assistant" and isinstance(entry.content, str) and entry.content.strip():
            return entry.content
    return ""


async def _child_items(
    storage: Any, since_ms: int, limit: int, *, previews: bool = True
) -> list[dict[str, Any]]:
    from agentos.gateway.rpc_session_children import child_state
    from agentos.session import attempts
    from agentos.session.keys import canonicalize_session_key

    lister = getattr(storage, "list_finished_spawned_sessions", None)
    if not callable(lister):
        return []
    rows = await lister(ended_since_ms=since_ms, limit=limit)
    # A child's state is the session tree's (``child_state``): its latest task
    # row, else its session row, so the two never disagree on how it ended.
    tasks_of = getattr(storage, "list_agent_tasks_for_sessions", None)
    keys = [canonicalize_session_key(row.session_key) for row in rows]
    grouped: dict[str, list[Any]] = {}
    if callable(tasks_of) and keys:
        try:
            grouped = await tasks_of(keys)
        except Exception:
            log.debug("activity.child_tasks_failed", exc_info=True)
    items: list[dict[str, Any]] = []
    for row, key in zip(rows, keys, strict=True):
        origin = row.origin if isinstance(row.origin, dict) else None
        record = attempts.attempt_of(origin)
        if record is not None and record.get("superseded_by"):
            # A retried attempt: its retry is the one that reports.
            continue
        tasks = sorted(
            grouped.get(key, []),
            key=lambda t: (int(getattr(t, "created_at", 0) or 0), str(getattr(t, "task_id", ""))),
        )
        state = child_state(row, tasks)["status"]
        if state not in _ENDED_STATES:
            # Running again (a follow-up turn): it reports when that ends.
            continue
        failed = state != "done"
        kind = "acp" if (origin or {}).get("kind") == "acp" else "subagent"
        items.append(
            {
                "id": f"child:{row.session_key}:{row.ended_at}",
                "kind": "child",
                "state": "failed" if failed else "done",
                "needsInput": False,
                "read": False,
                "createdAt": row.ended_at,
                "sessionKey": row.session_key,
                "parentKey": row.spawned_by,
                "title": row.derived_title or row.session_key,
                "preview": _preview(await _last_reply(storage, row.session_id)) if previews else "",
                "status": str(row.status),
                "outcome": "failed" if failed else "succeeded",
                "agentId": row.agent_id,
                "childKind": kind,
            }
        )
    return items


async def _cron_items(scheduler: Any, since: datetime, limit: int) -> list[dict[str, Any]]:
    from agentos.scheduler.types import run_status

    get_problem_runs = getattr(scheduler, "get_problem_runs", None)
    if not callable(get_problem_runs):
        return []
    runs = await get_problem_runs(since, limit)
    names: dict[str, str] = {}
    items: list[dict[str, Any]] = []
    for run in runs:
        if run.job_id not in names:
            job = await scheduler.get_job(run.job_id)
            names[run.job_id] = (getattr(job, "name", "") or run.job_id) if job else run.job_id
        status = run_status(run)
        items.append(
            {
                "id": f"cron:{run.id}",
                "kind": "cron",
                "state": "failed" if status == "error" else "idle",
                "needsInput": False,
                "read": False,
                "createdAt": _ms(run.finished_at or run.started_at),
                "sessionKey": run.session_key or None,
                "title": names[run.job_id],
                "preview": _preview(run.error or run.summary),
                "jobId": run.job_id,
                "runId": run.id,
                "status": status,
            }
        )
    return items


async def _collect(
    *, storage: Any, scheduler: Any, now: int, source_limit: int = MAX_LIMIT
) -> list[dict[str, Any]]:
    """Every item of every source (up to *source_limit* each), with its ``read`` mark."""
    since_ms = now - LOOKBACK_DAYS * 24 * 3600 * 1000
    items: list[dict[str, Any]] = []
    try:
        items.extend(_approval_items())
    except Exception:
        log.warning("activity.approvals_failed", exc_info=True)
    if storage is not None:
        for source in (
            _question_items(storage),
            # Marking every item read needs no transcript read per child.
            _child_items(storage, since_ms, source_limit, previews=source_limit <= MAX_LIMIT),
        ):
            try:
                items.extend(await source)
            except Exception:
                log.warning("activity.source_failed", exc_info=True)
    if scheduler is not None:
        since = datetime.fromtimestamp(since_ms / 1000, tz=UTC)
        try:
            items.extend(await _cron_items(scheduler, since, source_limit))
        except Exception:
            log.warning("activity.cron_failed", exc_info=True)

    readable = [item["id"] for item in items if not item["needsInput"]]
    read: set[str] = set()
    if readable and storage is not None and callable(getattr(storage, "list_activity_reads", None)):
        read = await storage.list_activity_reads(readable)
    for item in items:
        item["read"] = item["id"] in read
    return items


async def build_inbox(
    *,
    storage: Any,
    scheduler: Any,
    limit: int = DEFAULT_LIMIT,
    include_read: bool = False,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """The inbox as ``activity.inbox`` returns it."""
    now = now_ms if now_ms is not None else int(time.time() * 1000)
    items = await _collect(storage=storage, scheduler=scheduler, now=now)
    if not include_read:
        items = [item for item in items if not item["read"]]
    items.sort(key=lambda item: (item.get("createdAt") or 0, item["id"]), reverse=True)
    return {
        "items": items[:limit],
        "needsYou": sum(1 for item in items if item["needsInput"]),
        "unread": sum(1 for item in items if not item["needsInput"] and not item["read"]),
        "truncated": len(items) > limit,
        "now": now,
    }


async def mark_read(
    *,
    storage: Any,
    scheduler: Any,
    ids: list[str] | None,
    all_items: bool,
    before_ms: int | None = None,
    now_ms: int | None = None,
) -> dict[str, Any]:
    """Mark items read; an item that needs input is refused (``ValueError``).

    ``all_items`` marks every unread item that came in up to *before_ms*
    (default now), however many: not only the ones a page of the inbox
    lists. An item that came in after it (one the client had not shown yet)
    stays unread.
    """
    now = now_ms if now_ms is not None else int(time.time() * 1000)
    if all_items:
        cursor = now if before_ms is None else min(before_ms, now)
        listed = await _collect(
            storage=storage, scheduler=scheduler, now=now, source_limit=MAX_MARK_ALL
        )
        targets = [
            item["id"]
            for item in listed
            if not item["needsInput"]
            and not item["read"]
            and (item.get("createdAt") or 0) <= cursor
        ]
    else:
        targets = list(dict.fromkeys(ids or []))
        waiting = [item_id for item_id in targets if item_kind(item_id) in NEEDS_INPUT_KINDS]
        if waiting:
            raise NeedsInputError(waiting)
        unknown = [item_id for item_id in targets if item_kind(item_id) not in READABLE_KINDS]
        if unknown:
            raise ValueError(f"Not an inbox item id: {unknown[0][:80]}")
    marked = 0
    if targets:
        marked = await storage.mark_activity_read(
            targets,
            read_at=now,
            forget_before=now - READ_RETENTION_DAYS * 24 * 3600 * 1000,
        )
        notify_activity_changed("read")
    return {"marked": marked}


class NeedsInputError(ValueError):
    """Items that wait for an answer cannot be marked read."""

    def __init__(self, ids: list[str]) -> None:
        super().__init__("These items wait for an answer and leave the inbox when answered")
        self.ids = ids


# ── Live updates ───────────────────────────────────────────────────────────

Broadcast = Callable[[str, dict[str, Any]], Awaitable[None]]


class ActivityBroadcaster:
    """Sends one ``activity.changed`` per burst of changes to Control connections."""

    def __init__(self, loop: asyncio.AbstractEventLoop, broadcast: Broadcast) -> None:
        self._loop = loop
        self._broadcast = broadcast
        self._reasons: set[str] = set()
        self._pending: asyncio.TimerHandle | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._removers: list[Callable[[], None]] = []

    def install(self) -> ActivityBroadcaster:
        from agentos.application.approval_events import add_approval_listener

        self._removers.append(add_activity_listener(self))
        # A prompt queued or answered changes the inbox too.
        self._removers.append(add_approval_listener(lambda _event, _payload: self("approval")))
        return self

    def uninstall(self) -> None:
        for remove in self._removers:
            remove()
        self._removers.clear()
        if self._pending is not None:
            self._pending.cancel()
            self._pending = None

    def __call__(self, reason: str) -> None:
        if self._loop.is_closed():
            return
        try:
            self._loop.call_soon_threadsafe(self._on_loop, reason)
        except RuntimeError:
            return

    def _on_loop(self, reason: str) -> None:
        self._reasons.add(reason)
        if self._pending is None:
            self._pending = self._loop.call_later(DEBOUNCE_S, self._flush)

    def _flush(self) -> None:
        self._pending = None
        reasons = sorted(self._reasons)
        self._reasons.clear()
        task = self._loop.create_task(self._deliver({"reasons": reasons}))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _deliver(self, payload: dict[str, Any]) -> None:
        try:
            await self._broadcast(ACTIVITY_CHANGED, payload)
        except Exception:
            log.debug("activity_broadcast.send_failed", exc_info=True)

    async def drain(self) -> None:
        """Wait for a pending burst to go out (tests, shutdown)."""
        if self._pending is not None:
            self._pending.cancel()
            self._flush()
        for _ in range(3):
            await asyncio.sleep(0)
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)


def install_activity_broadcaster(
    loop: asyncio.AbstractEventLoop | None = None,
) -> ActivityBroadcaster:
    """Push ``activity.changed`` to every Control connection on inbox changes."""
    from agentos.gateway.websocket import get_registry

    async def _broadcast(event_name: str, payload: dict[str, Any]) -> None:
        await get_registry().broadcast_control(event_name, payload)

    return ActivityBroadcaster(loop or asyncio.get_running_loop(), _broadcast).install()


async def cron_run_listener(job: Any, execution: Any) -> None:
    """A scheduler run listener: a failed or held-back run changes the inbox."""
    from agentos.scheduler.types import run_status

    if run_status(execution) != "ok":
        notify_activity_changed("cron")
