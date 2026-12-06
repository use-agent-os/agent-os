"""SessionManager — high-level lifecycle operations over SessionStorage."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from agentos.compat import aiosqlite
from agentos.engine.steps.inject_time_prefix import stamp as _stamp_time_prefix
from agentos.paths import default_agentos_home
from agentos.session.compaction import (
    CompactionConfig,
    CompactionRequest,
    CompactionResult,
    compact_context,
    compaction_skip_reason,
)
from agentos.session.compaction_lifecycle import new_compaction_id
from agentos.session.compaction_state import (
    build_structured_summary_from_text,
    extract_compaction_obligations,
)
from agentos.session.keys import canonicalize_session_key, is_acp_key, normalize_agent_id
from agentos.session.models import (
    MemoryDurableReceipt,
    ProjectNode,
    SessionContextState,
    SessionIntent,
    SessionLifecycle,
    SessionNode,
    SessionStatus,
    SessionSummary,
    TranscriptEntry,
)
from agentos.session.naming import normalize_session_name
from agentos.session.runtime_state import (
    end_chat_unlocks,
    end_session_team,
    end_waiting_session,
    evict_session_runtime_state,
    session_awaits_its_end,
)
from agentos.session.storage import SessionStorage
from agentos.session.tokenizer import estimate_tokens
from agentos.session_messaging import envelope as peer_envelope


def _validate_iana_name(name: str) -> str | None:
    """Return ``name`` if it is a resolvable IANA timezone, else None."""
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None
    return name


def _resolve_local_tz_name() -> str:
    """Best-effort IANA timezone name; falls back to ``"UTC"``."""
    for env_var in ("AGENTOS_TIMEZONE", "TZ"):
        candidate = os.environ.get(env_var)
        if candidate and (resolved := _validate_iana_name(candidate)):
            return resolved

    local_tz = datetime.now().astimezone().tzinfo
    if local_tz is not None:
        name = getattr(local_tz, "key", None) or str(local_tz)
        if name and (resolved := _validate_iana_name(name)):
            return resolved

    try:
        link = os.readlink("/etc/localtime")
    except OSError:
        link = ""
    if "zoneinfo/" in link:
        name = link.split("zoneinfo/", 1)[1]
        if resolved := _validate_iana_name(name):
            return resolved

    try:
        import tzlocal  # type: ignore[import-not-found]

        name = tzlocal.get_localzone_name()  # type: ignore[no-untyped-call]
        if name and (resolved := _validate_iana_name(str(name))):
            return resolved
    except Exception:
        pass

    return "UTC"


class ProjectUpdateConflictError(Exception):
    """A project write lost a compare-and-swap: the row changed since read."""


def _now_ms() -> int:
    return int(datetime.now(tz=UTC).timestamp() * 1000)


def _now_iso() -> str:
    return datetime.now(tz=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@contextlib.asynccontextmanager
async def _null_async_context() -> AsyncIterator[None]:
    yield


def _session_mutation_context(
    mutation_context: Callable[[], contextlib.AbstractAsyncContextManager[None]] | None,
) -> contextlib.AbstractAsyncContextManager[None]:
    return mutation_context() if mutation_context is not None else _null_async_context()


def _compaction_flush_status_for_persistence(status: str | None) -> str:
    if not status:
        return "unknown"
    if status == "unsafe":
        return "degraded_forensic"
    return status


def _archive_dir() -> Path:
    return Path(
        os.environ.get(
            "AGENTOS_SESSION_ARCHIVE_DIR",
            str(default_agentos_home() / "session-archive"),
        )
    )


def _safe_archive_part(value: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", value).strip("-.") or "session"


def _stable_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _summary_to_revise(summaries: list[SessionSummary]) -> SessionSummary | None:
    """The newest durable summary, which a manual compaction revises.

    Only a summary with a compaction id can be superseded in replay (the new
    summary names it), so one without is left to replay on its own.
    """
    for summary in reversed(summaries):
        if summary.summary_text.strip():
            return summary if summary.compaction_id else None
    return None


def _as_a_model_reads_it(entry: TranscriptEntry) -> str:
    """The row's text, inside its frame when another session sent it."""
    content = entry.content or ""
    if entry.role != "user" or not content:
        return content
    peer = peer_envelope.for_framing(peer_envelope.row_provenance(entry))
    if peer is None:
        return content
    return peer_envelope.render_for_model(peer, content, message_id=entry.message_id)


def _copy_provenance(source: TranscriptEntry, target: TranscriptEntry) -> None:
    target.provenance_kind = source.provenance_kind
    target.provenance_origin_session_id = source.provenance_origin_session_id
    target.provenance_source_session_key = source.provenance_source_session_key
    target.provenance_source_channel = source.provenance_source_channel
    target.provenance_source_tool = source.provenance_source_tool
    target.provenance_envelope = (
        dict(source.provenance_envelope) if source.provenance_envelope else None
    )


def _is_a_peers(entry: TranscriptEntry) -> bool:
    return (
        entry.role == "user"
        and peer_envelope.for_framing(peer_envelope.row_provenance(entry)) is not None
    )


def _kept_row_sources(
    kept: list[dict[str, Any]], preserved: list[TranscriptEntry]
) -> list[TranscriptEntry | None]:
    """For each kept row, the preserved row it is, or ``None``.

    By message id: the compactor's callers name the rows they keep, and
    nothing else says a kept row is another session's. A kept row without an
    id is a preserved row only when that row is not a peer's and its role
    and stored text are that row's.
    """
    by_id = {row.message_id: row for row in preserved}
    sources: list[TranscriptEntry | None] = []
    claimed: set[int] = set()
    for raw in kept:
        message_id = raw.get("message_id")
        source = by_id.get(message_id) if isinstance(message_id, str) else None
        if source is not None and (source.role != raw.get("role") or id(source) in claimed):
            source = None
        if source is not None:
            claimed.add(id(source))
        sources.append(source)
    for index, raw in enumerate(kept):
        if sources[index] is not None or isinstance(raw.get("message_id"), str):
            continue
        for row in preserved:
            if (
                id(row) not in claimed
                and row.role == raw.get("role")
                and raw.get("content") == row.content
                and not _is_a_peers(row)
            ):
                sources[index] = row
                claimed.add(id(row))
                break
    return sources


def _compaction_entry_payloads(entries: list[TranscriptEntry]) -> list[dict[str, Any]]:
    # What a summariser is given must not show a peer's text as the
    # operator's: the rows carry the text as sent, the frame is added here.
    # ``message_id`` says which row a kept entry is when it comes back.
    return [
        {
            "message_id": e.message_id,
            "role": e.role,
            "content": _as_a_model_reads_it(e),
            "token_count": e.token_count,
            "tool_calls": e.tool_calls,
            "tool_call_id": e.tool_call_id,
            "reasoning_content": e.reasoning_content,
            "turn_usage": e.turn_usage,
        }
        for e in entries
    ]


@dataclass(frozen=True)
class TranscriptSnapshot:
    """Which persisted rows a running agent built its in-memory history from.

    Captured by the turn runner right after it loads history, handed back on
    ``persist_compaction_result`` so an inline compaction only rewrites and
    archives rows the compactor actually saw. ``through_message_id`` is the
    last such row; ``None`` means the agent holds no persisted rows at all
    (for example right after a full compaction), so every transcript row is
    newer than the snapshot. ``message_id`` is used rather than the row id
    because a compaction rewrite re-inserts rows and renumbers them.
    """

    session_id: str
    through_message_id: str | None


def _split_at_snapshot(
    entries: list[TranscriptEntry],
    snapshot: TranscriptSnapshot,
) -> tuple[list[TranscriptEntry], list[TranscriptEntry]] | None:
    """Split *entries* into (rows inside the snapshot, rows appended after it).

    Returns ``None`` when the anchor row is gone -- the transcript was reset,
    truncated or compacted from under the caller -- so the stale result must
    not be applied to it.
    """
    if snapshot.through_message_id is None:
        return [], list(entries)
    for index in range(len(entries) - 1, -1, -1):
        if entries[index].message_id == snapshot.through_message_id:
            return list(entries[: index + 1]), list(entries[index + 1 :])
    return None


def _transcript_preimage(entries: list[TranscriptEntry]) -> tuple[tuple[Any, ...], ...]:
    return tuple(
        (
            entry.id,
            entry.message_id,
            entry.role,
            entry.content,
            entry.tool_call_id,
            entry.reasoning_content,
            entry.token_count,
            _stable_json(entry.tool_calls),
            _stable_json(entry.turn_usage),
        )
        for entry in entries
    )


def _is_harness_session(node: Any, session_key: str) -> bool:
    """A coding-harness (ACP) session: its ``lifecycle`` is the harness's to write."""
    if is_acp_key(session_key):
        return True
    origin = getattr(node, "origin", None)
    return isinstance(origin, dict) and origin.get("kind") == "acp"


class SessionManager:
    """
    Orchestrates session lifecycle: create, resume, append, branch, archive, prune.

    All I/O is async; callers must await every method.
    """

    def __init__(
        self,
        storage: SessionStorage,
        memory_sync_notify: Callable[[int], None] | None = None,
        *,
        inject_time_prefix: bool = True,
        time_prefix_tz: str | None = None,
        agent_registry: Any = None,
        task_runtime: Any = None,
        checkpoint_workspace_dir: str | Path | None = None,
    ) -> None:
        self._storage = storage
        self._memory_sync_notify = memory_sync_notify
        self._inject_time_prefix = inject_time_prefix
        self._time_prefix_tz = time_prefix_tz
        self._agent_registry = agent_registry
        self._task_runtime = task_runtime
        self._harness_closer: Callable[[str, str], Awaitable[Any]] | None = None
        self._lifecycle_listener: Callable[[str, str], Awaitable[Any]] | None = None
        self._checkpoint_workspace_dir = (
            Path(checkpoint_workspace_dir).expanduser()
            if checkpoint_workspace_dir is not None
            else None
        )
        # In-process epoch cache so _emit_to_subscribers can
        # read the current epoch without a DB round-trip on every event.
        # Invalidated (updated) whenever increment_epoch commits a new value.
        self._epoch_cache: dict[str, int] = {}

    @property
    def storage(self) -> SessionStorage:
        """Storage service used by gateway/RPC composition without private access."""
        return self._storage

    def get_cached_epoch(self, session_key: str) -> int | None:
        """Return the in-process epoch cache value for high-frequency event emits."""
        return self._epoch_cache.get(session_key)

    def set_cached_epoch(self, session_key: str, epoch: int) -> None:
        """Update the in-process epoch cache after durable epoch changes."""
        self._epoch_cache[session_key] = epoch

    def attach_task_runtime(self, task_runtime: Any) -> None:
        """Attach the TaskRuntime so kill_session can cancel running children."""
        self._task_runtime = task_runtime

    def attach_harness_closer(
        self, closer: Callable[[str, str], Awaitable[Any]] | None
    ) -> None:
        """Attach what closes a coding-harness session: ``closer(session_key, reason)``.

        A harness session's ``lifecycle`` belongs to the harness
        (``AcpSessionManager.close``); the cascade asks it to close the ones
        under a session that ended.
        """
        self._harness_closer = closer

    def attach_lifecycle_listener(
        self, listener: Callable[[str, str], Awaitable[Any]] | None
    ) -> None:
        """Attach what is told when a session opens, closes or is archived.

        ``listener(session_key, lifecycle)``, after the write, once per change
        (a session closed twice is told once). The gateway announces it to
        clients as ``sessions.changed``: ``status`` only says how the latest
        run ended, and a closed session can keep the status it had.
        """
        self._lifecycle_listener = listener

    async def _lifecycle_changed(
        self, session_key: str, lifecycle: str, *, was: str | None
    ) -> None:
        """Tell the listener *session_key* went from *was* to *lifecycle*."""
        listener = self._lifecycle_listener
        if listener is None or (was is not None and str(was) == str(lifecycle)):
            return
        try:
            await listener(session_key, str(SessionLifecycle(lifecycle).value))
        except Exception:  # noqa: BLE001 - the change is made; telling is best effort
            import structlog as _structlog

            _structlog.get_logger(__name__).warning(
                "session.lifecycle_listener_failed", session_key=session_key, exc_info=True
            )

    async def _lifecycle_of(self, session_key: str) -> str | None:
        node = await self._storage.get_session(session_key)
        return str(node.lifecycle) if node is not None else None

    def _resolve_time_prefix_tz(self) -> str:
        return self._time_prefix_tz or _resolve_local_tz_name()

    def _maybe_stamp_user_message(self, role: str, content: Any) -> Any:
        if not self._inject_time_prefix or role != "user":
            return content
        # JSON envelopes (attachments) — callers stamp the inner "text" themselves.
        if isinstance(content, str) and content.lstrip().startswith("{"):
            return content
        return self.stamp_user_text(content)

    def stamp_user_text(self, content: Any) -> Any:
        """Stamp raw user text with the configured time prefix."""
        if not self._inject_time_prefix:
            return content
        tz_name = self._resolve_time_prefix_tz()
        try:
            now = datetime.now(tz=ZoneInfo(tz_name))
        except (ZoneInfoNotFoundError, ValueError, OSError):
            now = datetime.now(tz=UTC)
            tz_name = "UTC"
        return _stamp_time_prefix(content, now, tz_name)

    # ── Lifecycle ────────────────────────────────────────────────────────────

    @staticmethod
    def _normalize_name_field(fields: dict[str, Any]) -> dict[str, Any]:
        """Return *fields* with ``display_name`` put through the shared normalizer.

        ``agentos.session.naming`` documents itself as the funnel every write
        path goes through, but only the RPC handlers actually called it, so a
        writer that reaches the manager directly stored the name raw — the cron
        ``agent_run`` handler builds one out of the job's user-typed ``--name``.
        Normalizing at the manager makes this the choke point the docstring
        claims, the way ``canonicalize_session_key`` and ``normalize_agent_id``
        already are. The normalizer is idempotent, so callers that already run
        it are unaffected.
        """
        if "display_name" not in fields:
            return fields
        normalized = dict(fields)
        normalized["display_name"] = normalize_session_name(fields["display_name"])
        return normalized

    async def create(
        self,
        session_key: str,
        agent_id: str = "main",
        **kwargs: Any,
    ) -> SessionNode:
        """Create a new session entry. Raises ValueError if key already exists."""
        session_key = canonicalize_session_key(session_key)
        agent_id = normalize_agent_id(agent_id)
        kwargs = self._normalize_name_field(kwargs)
        existing = await self._storage.get_session(session_key)
        if existing is not None:
            raise ValueError(f"Session already exists: {session_key}")
        if kwargs.get("project_id"):
            await self._require_project(str(kwargs["project_id"]))

        now = _now_ms()
        node = SessionNode(
            session_key=session_key,
            session_id=str(uuid.uuid4()),
            agent_id=agent_id,
            created_at=now,
            updated_at=now,
            started_at=now,
            status=SessionStatus.RUNNING,
            **kwargs,
        )
        await self._storage.upsert_session(node)
        return node

    async def get_or_create(
        self,
        session_key: str,
        agent_id: str = "main",
        **kwargs: Any,
    ) -> tuple[SessionNode, bool]:
        """Return (session, created). created=True if a new session was made."""
        session_key = canonicalize_session_key(session_key)
        agent_id = normalize_agent_id(agent_id)
        existing = await self._storage.get_session(session_key)
        if existing is not None:
            return existing, False
        node = await self.create(session_key, agent_id=agent_id, **kwargs)
        return node, True

    async def get_session(self, session_key: str) -> SessionNode | None:
        """Return the session node for ``session_key`` without mutating it."""

        session_key = canonicalize_session_key(session_key)
        return await self._storage.get_session(session_key)

    async def get_agent_config(self, agent_id: str) -> dict[str, Any] | None:
        """Return the registry entry for ``agent_id``, or None when unavailable.

        Returns None (rather than raising) when the registry is not wired or
        the agent does not exist; callers treat None as "not configured" and
        fall back to defaults.
        """
        if self._agent_registry is None:
            return None
        list_agents = getattr(self._agent_registry, "list_agents", None)
        if not callable(list_agents):
            return None
        normalized = normalize_agent_id(agent_id)
        try:
            entries = await list_agents(include_builtin=True)
        except Exception:
            return None
        for entry in entries or []:
            if not isinstance(entry, dict):
                continue
            entry_id = entry.get("id") or entry.get("agent_id")
            if entry_id and normalize_agent_id(str(entry_id)) == normalized:
                return entry
        return None

    async def list_sessions(
        self,
        agent_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
        offset: int = 0,
        spawned_by: str | None = None,
        project_id: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return JSON-serializable session rows for tool/RPC consumers."""
        if agent_id is not None:
            agent_id = normalize_agent_id(agent_id)
        rows = await self._storage.list_sessions(
            agent_id=agent_id,
            status=status,
            limit=limit,
            offset=offset,
            spawned_by=spawned_by,
            project_id=project_id,
        )
        return [row.model_dump(mode="json") for row in rows]

    @property
    def has_agent_registry(self) -> bool:
        """True when an AgentRegistry is attached.

        Lets callers distinguish ``get_agent_config`` returning ``None``
        because no registry is wired (preserve legacy "no existence check"
        behavior) from ``None`` because the agent is genuinely unknown.
        """
        return self._agent_registry is not None

    async def read_transcript(
        self,
        session_key: str,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Return JSON-serializable transcript entries for a session."""
        session_key = canonicalize_session_key(session_key)
        entries = await self.get_transcript(session_key, limit=limit)
        return [entry.model_dump(mode="json") for entry in entries]

    async def inject_message(
        self,
        session_key: str,
        message: str,
        provenance: str | dict[str, Any] = "inter_session",
    ) -> bool:
        """Append a user message to a session with provenance metadata."""
        if isinstance(provenance, str):
            provenance_payload: dict[str, Any] = {"kind": provenance}
        else:
            provenance_payload = provenance
        await self.append_message(
            session_key,
            role="user",
            content=message,
            provenance=provenance_payload,
        )
        return True

    async def kill_session(
        self, session_key: str, *, source: str = "agent_tool_kill"
    ) -> SessionNode:
        """Mark a session as killed and (when policy allows) cascade to children.

        Cascade is gated by the parent agent's
        ``subagents.cascade_on_parent_kill`` policy (default True) so workflows
        that intentionally rely on orphan children completing can opt out.
        Children are killed first so the parent's KILLED status persists.
        The cascade reaches everything under the session, at any depth: what
        still runs is killed, and what already ended is closed
        (:meth:`_cascade_kill_children`).

        The session is closed with it (``lifecycle``), in the same write as
        its end, except a coding-harness session: a killed harness turn is
        resumed by the next message, and only closing the harness closes it
        (:meth:`agentos.acp.manager.AcpSessionManager.close`). The cascade
        does close the harness sessions under the session
        (:meth:`_end_harness_child`).

        A subagent killed while it waits for its children has no turn whose
        end would tell its parent: it is reported as cancelled by *source*
        (the parent agent's ``subagents kill``; ``parent_session_kill`` for
        the sessions the cascade reaches).
        """
        session_key = canonicalize_session_key(session_key)
        node = await self._storage.get_session(session_key)
        waiting = (
            node is not None
            and bool(node.spawned_by)
            # A coding-harness session has no children of its own to wait for.
            and not is_acp_key(session_key)
            and self._task_runtime is not None
            and await session_awaits_its_end(session_key, session_manager=self)
        )

        if node is not None and await self._cascade_on_kill(node):
            await self._cascade_kill_children(session_key)

        # Killed for good, unlike a stopped turn (also ``killed``): it takes
        # no further message.
        finished = await self.finish(
            session_key,
            status=SessionStatus.KILLED,
            lifecycle=None if _is_harness_session(node, session_key) else SessionLifecycle.CLOSED,
        )
        if waiting:
            await end_waiting_session(
                session_key, source=source, session_manager=self, task_runtime=self._task_runtime
            )
            # Its wake, enqueued while it was being killed: that turn's end reports it.
            await self._cancel_task_runtime(session_key, reason=source)
        return finished

    async def _cascade_on_kill(self, node: SessionNode) -> bool:
        """Resolve cascade_on_parent_kill for the session being killed."""
        agent_id = getattr(node, "agent_id", None) or "main"
        entry = await self.get_agent_config(agent_id)
        if isinstance(entry, dict):
            policy = entry.get("subagents")
            if isinstance(policy, dict) and "cascade_on_parent_kill" in policy:
                return bool(policy["cascade_on_parent_kill"])
        # Default: cascade. Matches AgentSubagentDefaults.cascade_on_parent_kill.
        return True

    async def close_session(
        self, session_key: str, *, source: str = "agent_tool_kill"
    ) -> SessionNode:
        """Close a session whose run is already over, with everything under it.

        What :meth:`kill_session` is to a running subagent: the session takes
        no further message, a turn a later message started on it is stopped,
        and the cascade reaches its children. The row's record of how its run
        ended (status, times) is left as it is. Raises ``KeyError`` when the
        session is gone.
        """
        session_key = canonicalize_session_key(session_key)
        node = await self._storage.get_session(session_key)
        if node is None:
            raise KeyError(f"Session not found: {session_key}")
        await self._cancel_task_runtime(session_key, reason=source)
        if await self._cascade_on_kill(node):
            await self._cascade_kill_children(session_key)
        if not _is_harness_session(node, session_key):
            was = node.lifecycle
            await self._storage.set_session_lifecycle(session_key, SessionLifecycle.CLOSED)
            node.lifecycle = SessionLifecycle.CLOSED
            await self._lifecycle_changed(session_key, SessionLifecycle.CLOSED, was=was)
        return node

    async def _children_of(self, parent_session_key: str) -> list[SessionNode]:
        """Every session *parent_session_key* spawned, whatever its status."""
        children: list[SessionNode] = []
        page = 0
        page_size = 100
        while True:
            try:
                batch = await self._storage.list_sessions(
                    spawned_by=parent_session_key,
                    limit=page_size,
                    offset=page * page_size,
                )
            except Exception:
                break
            if not batch:
                break
            children.extend(batch)
            if len(batch) < page_size:
                break
            page += 1
        return children

    async def _cascade_kill_children(self, parent_session_key: str) -> None:
        """End everything *parent_session_key* spawned, at any depth.

        A child still running is killed (:meth:`kill_session`, which goes on
        to its own children). A child whose run ended keeps the record of that
        run and is closed (:meth:`close_session`): it would otherwise go on
        taking messages under a parent that is gone, and a turn such a message
        started is stopped. Its own children are reached through it, so a
        grandchild busy under an idle child is not missed. A child already
        closed may have been closed on its own, with no cascade, so the
        cascade still goes on to its children (under the same
        ``cascade_on_parent_kill`` rule as for any other child). A
        coding-harness child is closed through the harness
        (:meth:`_end_harness_child`).
        """
        for child in await self._children_of(parent_session_key):
            child_key = canonicalize_session_key(getattr(child, "session_key", None))
            if not child_key:
                continue
            status = str(getattr(getattr(child, "status", None), "value", None) or child.status)
            closed = getattr(child, "lifecycle", SessionLifecycle.OPEN) == SessionLifecycle.CLOSED
            try:
                if _is_harness_session(child, child_key):
                    if not closed:
                        await self._end_harness_child(child_key, running=status == "running")
                elif status == str(SessionStatus.RUNNING):
                    await self._cancel_task_runtime(child_key, reason="parent_session_kill")
                    await self.kill_session(child_key, source="parent_session_kill")
                elif not closed:
                    await self.close_session(child_key, source="parent_session_kill")
                elif await self._cascade_on_kill(child):
                    await self._cascade_kill_children(child_key)
            except KeyError:
                # Child already gone — fine.
                continue

    async def _end_harness_child(self, session_key: str, *, running: bool) -> None:
        """Close a coding-harness session under a session that ended.

        Left open it would be resumed by the next message from any session
        that reaches it, under a parent that is gone. The harness closes it
        (process, ``origin.closed``, ``lifecycle``); when there is no harness
        runtime, or closing it failed, the row is closed directly so that no
        message is taken either way.
        """
        reason = "parent_session_kill"
        if running:
            await self._cancel_task_runtime(session_key, reason=reason)
            await self.kill_session(session_key, source=reason)
        if self._harness_closer is not None:
            try:
                await self._harness_closer(session_key, reason)
            except Exception:  # noqa: BLE001 - the row is closed below either way
                import structlog as _structlog

                _structlog.get_logger(__name__).warning(
                    "session.harness_close_failed", session_key=session_key, exc_info=True
                )
        was = await self._lifecycle_of(session_key)
        if not await self._storage.set_session_lifecycle(session_key, SessionLifecycle.CLOSED):
            raise KeyError(f"Session not found: {session_key}")
        await self._lifecycle_changed(session_key, SessionLifecycle.CLOSED, was=was)

    async def wait_for_completion(
        self,
        session_key: str,
        poll_interval: float = 0.1,
    ) -> dict[str, Any]:
        """Poll until a session reaches a terminal lifecycle status."""
        terminal = {
            SessionStatus.DONE,
            SessionStatus.FAILED,
            SessionStatus.KILLED,
            SessionStatus.TIMEOUT,
        }
        while True:
            node = await self.get_session(session_key)
            if node is None:
                raise KeyError(f"Session not found: {session_key}")
            if node.status in terminal:
                payload = node.model_dump(mode="json")
                payload["waited"] = True
                return payload
            await asyncio.sleep(poll_interval)

    async def apply_intent(
        self,
        session_key: str,
        intent: SessionIntent | str,
        *,
        agent_id: str = "main",
        **create_kwargs: Any,
    ) -> tuple[SessionNode, bool]:
        """Apply transcript semantics for ``session_key``.

        Returns ``(node, rotated_or_created)``. ``rotated_or_created`` is true
        when a new transcript identity is created.
        """

        session_key = canonicalize_session_key(session_key)
        agent_id = normalize_agent_id(agent_id)
        resolved = SessionIntent(intent)
        existing = await self._storage.get_session(session_key)
        if resolved is SessionIntent.NEW_CHAT and existing is not None:
            raise ValueError("session_key conflict")
        if existing is None:
            node = await self.create(session_key, agent_id=agent_id, **create_kwargs)
            return node, True
        if resolved is SessionIntent.RESET_SAME_KEY:
            node = await self._rotate_session_id(existing)
            return node, True
        existing.updated_at = _now_ms()
        await self._storage.upsert_session(existing)
        return existing, False

    async def _rotate_session_id(self, node: SessionNode) -> SessionNode:
        old_session_id = node.session_id
        # A chat that starts over is locked for every browser that unlocked it.
        end_chat_unlocks(node.session_key)
        await self._archive_session_identity(node, require_success=True)
        await self._storage.delete_transcript(old_session_id)
        await self._storage.delete_summaries(old_session_id)
        await self._storage.invalidate_context_states(
            node.session_key,
            reason="session_reset",
        )
        node.session_id = str(uuid.uuid4())
        node.updated_at = _now_ms()
        node.input_tokens = 0
        node.output_tokens = 0
        node.total_tokens = 0
        node.total_tokens_fresh = False
        node.estimated_cost_usd = 0.0
        node.total_cost_usd = 0.0
        node.billed_cost_usd = 0.0
        node.estimated_cost_component_usd = 0.0
        node.cost_source = "none"
        node.missing_cost_entries = 0
        node.cache_read = 0
        node.cache_write = 0
        node.context_tokens = None
        node.compaction_count = 0
        await self._storage.upsert_session(node)
        return node

    async def _archive_session_identity(
        self, node: SessionNode, *, require_success: bool = False
    ) -> bool:
        """Best-effort raw archive before a same-key transcript reset.

        Returns ``True`` when a non-empty archive file was written to disk,
        ``False`` when there was nothing to archive — an empty session is
        safe to rotate either way. A write *failure* on a non-empty session
        is a different outcome from "nothing to archive" and must not be
        folded into the same ``False``: with ``require_success=True`` (the
        destructive :meth:`_rotate_session_id` path, which deletes the
        transcript this archive is the only backup of) a failure raises
        instead, aborting the reset with a clear error rather than silently
        proceeding to delete an unarchived transcript.
        :meth:`rotate_session_id_archive_only` keeps ``require_success``
        false: it never deletes anything, so a failed backup there costs
        nothing but the backup itself.
        """

        try:
            entries = await self._storage.get_canonical_transcript(node.session_id)
            summaries = await self._storage.get_all_summaries(node.session_id)
            if not entries and not summaries:
                return False
            archive_dir = _archive_dir()
            archive_dir.mkdir(parents=True, exist_ok=True)
            safe_key = _safe_archive_part(node.session_key)
            safe_id = _safe_archive_part(node.session_id)
            path = archive_dir / f"{_now_ms()}-{safe_key}-{safe_id}.json"
            payload = {
                "schema_version": 1,
                "archived_at": _now_iso(),
                "reason": "reset_same_key",
                "session_key": node.session_key,
                "session_id": node.session_id,
                "session": node.model_dump(mode="json"),
                "transcript_entries": [entry.model_dump(mode="json") for entry in entries],
                "summaries": [summary.model_dump(mode="json") for summary in summaries],
            }
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            return True
        except Exception as exc:
            import structlog as _structlog

            _structlog.get_logger(__name__).warning(
                "session.archive_failed",
                session_key=node.session_key,
                session_id=node.session_id,
                error=str(exc),
                aborting_reset=require_success,
            )
            if require_success:
                raise RuntimeError(
                    f"Failed to archive session {node.session_key!r} before a "
                    "destructive reset; aborting rather than deleting an "
                    "unarchived transcript"
                ) from exc
            return False

    async def rotate_session_id_archive_only(self, session_key: str) -> SessionNode:
        """Rotate ``session_id`` after archiving, without deleting transcript rows.

        Non-destructive counterpart to :meth:`_rotate_session_id` used by the
        ``sessions.reset`` kill-switch path when the memory-flush service is
        unavailable. The full transcript + summaries are first archived to
        disk via :meth:`_archive_session_identity`; the old rows are then left
        in storage (keyed under the old ``session_id``) so nothing is lost.
        A fresh ``session_id`` makes the session read as empty going forward,
        matching the "New Chat" semantics while guaranteeing no data loss.
        """

        session_key = canonicalize_session_key(session_key)
        node = await self._storage.get_session(session_key)
        if node is None:
            raise KeyError(f"Session not found: {session_key}")
        # A chat that starts over is locked for every browser that unlocked it.
        end_chat_unlocks(node.session_key)
        await self._archive_session_identity(node)
        await self._storage.invalidate_context_states(
            node.session_key,
            reason="session_reset",
        )
        node.session_id = str(uuid.uuid4())
        node.updated_at = _now_ms()
        node.input_tokens = 0
        node.output_tokens = 0
        node.total_tokens = 0
        node.total_tokens_fresh = False
        node.estimated_cost_usd = 0.0
        node.total_cost_usd = 0.0
        node.billed_cost_usd = 0.0
        node.estimated_cost_component_usd = 0.0
        node.cost_source = "none"
        node.missing_cost_entries = 0
        node.cache_read = 0
        node.cache_write = 0
        node.context_tokens = None
        node.compaction_count = 0
        await self._storage.upsert_session(node)
        return node

    async def resume(self, session_key: str) -> SessionNode:
        """Load an existing session; touch updated_at."""
        session_key = canonicalize_session_key(session_key)
        node = await self._storage.get_session(session_key)
        if node is None:
            raise KeyError(f"Session not found: {session_key}")
        node.updated_at = _now_ms()
        await self._storage.upsert_session(node)
        return node

    async def update(self, session_key: str, **fields: Any) -> SessionNode:
        """Merge fields into an existing session and persist."""
        session_key = canonicalize_session_key(session_key)
        node = await self._storage.get_session(session_key)
        if node is None:
            raise KeyError(f"Session not found: {session_key}")
        fields = self._normalize_name_field(fields)
        for k, v in fields.items():
            if hasattr(node, k):
                setattr(node, k, v)
        node.updated_at = _now_ms()
        await self._storage.upsert_session(node)
        return node

    # ── Projects ─────────────────────────────────────────────────────────────

    PROJECT_NAME_MAX_CHARS = 200
    # Must equal TurnRunner.PROJECT_KNOWLEDGE_INJECT_MAX_CHARS: anything
    # accepted here is injected in full, so a larger write cap would mean
    # text that saves fine but is silently truncated out of every turn.
    # Rows written under the old 32k cap are grandfathered — validated only
    # on the next write, truncated at injection until then.
    PROJECT_KNOWLEDGE_MAX_CHARS = 24_000

    def _validate_project_fields(self, name: str | None, knowledge: str | None) -> None:
        if name is not None:
            if not name.strip():
                raise ValueError("Project name cannot be empty")
            if len(name) > self.PROJECT_NAME_MAX_CHARS:
                raise ValueError(f"Project name exceeds {self.PROJECT_NAME_MAX_CHARS} characters")
        if knowledge is not None and len(knowledge) > self.PROJECT_KNOWLEDGE_MAX_CHARS:
            raise ValueError(
                f"Project knowledge exceeds {self.PROJECT_KNOWLEDGE_MAX_CHARS} characters"
            )

    async def _require_project(self, project_id: str) -> ProjectNode:
        """Return the project or raise KeyError.

        Projects are cross-agent: sessions of any agent may join any project,
        so existence is the only membership requirement.
        """
        project = await self._storage.get_project(project_id)
        if project is None:
            raise KeyError(f"Project not found: {project_id}")
        return project

    async def create_project(
        self,
        agent_id: str,
        name: str,
        knowledge: str = "",
    ) -> dict[str, Any]:
        """Create a project. Names are unique across all projects.

        ``agent_id`` is not a membership boundary — it records the default
        agent that "new chat in project" starts sessions with.
        """
        agent_id = normalize_agent_id(agent_id)
        self._validate_project_fields(name, knowledge)
        name = name.strip()
        existing = await self._storage.list_projects()
        if any(p.name.casefold() == name.casefold() for p in existing):
            raise ValueError(f"Project name already exists: {name}")
        project = ProjectNode(agent_id=agent_id, name=name, knowledge=knowledge)
        try:
            await self._storage.upsert_project(project)
        except aiosqlite.IntegrityError as exc:
            # Unique-index backstop: a concurrent create won the name race.
            raise ValueError(f"Project name already exists: {name}") from exc
        return project.model_dump(mode="json")

    async def get_project(self, project_id: str) -> dict[str, Any] | None:
        project = await self._storage.get_project(project_id)
        if project is None:
            return None
        row = project.model_dump(mode="json")
        row["session_count"] = await self._storage.count_sessions_in_project(project_id)
        return row

    async def list_projects(self, agent_id: str | None = None) -> list[dict[str, Any]]:
        """Return project rows (with per-project session counts)."""
        projects = await self._storage.list_projects(agent_id=agent_id)
        counts = await self._storage.count_sessions_by_project()
        rows = []
        for project in projects:
            row = project.model_dump(mode="json")
            row["session_count"] = counts.get(project.project_id, 0)
            rows.append(row)
        return rows

    async def update_project(
        self,
        project_id: str,
        name: str | None = None,
        knowledge: str | None = None,
        expected_updated_at: int | None = None,
    ) -> dict[str, Any]:
        """Update name and/or knowledge of an existing project.

        Only the provided fields are written (a rename can no longer clobber
        a concurrent knowledge edit), and when ``expected_updated_at`` is
        given the write is a compare-and-swap: ``ProjectUpdateConflictError`` is
        raised if the row changed since the caller read it.
        """
        project = await self._storage.get_project(project_id)
        if project is None:
            raise KeyError(f"Project not found: {project_id}")
        self._validate_project_fields(name, knowledge)
        stripped_name: str | None = None
        if name is not None:
            stripped_name = name.strip()
            siblings = await self._storage.list_projects()
            if any(
                p.project_id != project_id and p.name.casefold() == stripped_name.casefold()
                for p in siblings
            ):
                raise ValueError(f"Project name already exists: {stripped_name}")
        try:
            updated = await self._storage.update_project_fields(
                project_id,
                updated_at=_now_ms(),
                name=stripped_name,
                knowledge=knowledge,
                expected_updated_at=expected_updated_at,
            )
        except aiosqlite.IntegrityError as exc:
            raise ValueError(f"Project name already exists: {stripped_name}") from exc
        if not updated:
            if await self._storage.get_project(project_id) is None:
                raise KeyError(f"Project not found: {project_id}")
            raise ProjectUpdateConflictError(f"Project changed since it was read: {project_id}")
        refreshed = await self._storage.get_project(project_id)
        if refreshed is None:
            raise KeyError(f"Project not found: {project_id}")
        row = refreshed.model_dump(mode="json")
        row["session_count"] = await self._storage.count_sessions_in_project(project_id)
        return row

    async def delete_project(self, project_id: str) -> int:
        """Delete a project; member sessions survive project-less.

        Returns the number of sessions detached. Raises KeyError when the
        project does not exist.
        """
        project = await self._storage.get_project(project_id)
        if project is None:
            raise KeyError(f"Project not found: {project_id}")
        return await self._storage.delete_project(project_id)

    async def move_session_to_project(
        self,
        session_key: str,
        project_id: str | None,
    ) -> SessionNode:
        """Attach a session to a project (or detach with ``project_id=None``).

        Single validation choke point for RPC, builtin tools, and CLI: the
        project must exist. Projects are cross-agent, so sessions of any
        agent may join any project.
        """
        session_key = canonicalize_session_key(session_key)
        node = await self._storage.get_session(session_key)
        if node is None:
            raise KeyError(f"Session not found: {session_key}")
        if project_id is not None:
            await self._require_project(project_id)
        return await self.update(session_key, project_id=project_id)

    async def set_session_pinned(self, session_key: str, pinned: bool) -> SessionNode:
        """Pin a session to the top of the session lists, or unpin it.

        Single choke point for the RPC, the CLI and the ``session_pin`` tool.
        Re-pinning a pinned session keeps its original ``pinned_at`` so the
        Pinned section's order does not shuffle on a repeated request.
        """
        session_key = canonicalize_session_key(session_key)
        node = await self._storage.get_session(session_key)
        if node is None:
            raise KeyError(f"Session not found: {session_key}")
        if pinned and node.pinned_at is not None:
            return node
        if not pinned and node.pinned_at is None:
            return node
        pinned_at = _now_ms() if pinned else None
        if not await self._storage.set_session_pinned_at(session_key, pinned_at):
            raise KeyError(f"Session not found: {session_key}")
        node.pinned_at = pinned_at
        return node

    async def get_project_knowledge_for_session(self, session_key: str) -> str | None:
        """Return the project knowledge text for a session, or None.

        None when the session doesn't exist, has no project, the project row
        is missing (tolerated silently), or the knowledge is blank.
        """
        session_key = canonicalize_session_key(session_key)
        node = await self._storage.get_session(session_key)
        if node is None or not node.project_id:
            return None
        project = await self._storage.get_project(node.project_id)
        if project is None:
            return None
        knowledge = project.knowledge.strip()
        return knowledge or None

    async def finish(
        self,
        session_key: str,
        status: str = SessionStatus.DONE,
        *,
        lifecycle: SessionLifecycle | None = None,
    ) -> SessionNode:
        """Mark a session as finished; set ended_at and runtime_ms.

        With *lifecycle* the session is also closed (or archived) in the same
        write, so its end and its closing cannot be told apart by a crash.
        """
        session_key = canonicalize_session_key(session_key)
        node = await self._storage.get_session(session_key)
        if node is None:
            raise KeyError(f"Session not found: {session_key}")
        now = _now_ms()
        node.status = status
        node.ended_at = now
        node.updated_at = now
        if node.started_at:
            node.runtime_ms = now - node.started_at
        # Only the end itself: the row as read above may be stale by now.
        end: dict[str, Any] = {}
        was = node.lifecycle
        if lifecycle is not None:
            end["lifecycle"] = SessionLifecycle(lifecycle)
            node.lifecycle = end["lifecycle"]
        await self._storage.finish_session(
            session_key,
            status=status,
            ended_at=now,
            runtime_ms=node.runtime_ms if node.started_at else None,
            **end,
        )
        if lifecycle is not None:
            await self._lifecycle_changed(session_key, end["lifecycle"], was=was)
        # Finished, not gone: a later turn (a follow-up to a child, a resume)
        # continues the same stream, so its position and replay buffer stay.
        self._evict_session_runtime_state(session_key, deleted=False)
        if node.spawned_by:
            # A child that ended is an inbox item (``activity.inbox``).
            from agentos.session.activity_events import notify_activity_changed

            notify_activity_changed("child")
        return node

    def _evict_session_runtime_state(self, session_key: str, *, deleted: bool = True) -> None:
        """Drop in-memory subagent and routing bookkeeping for ``session_key``.

        Called from ``finish`` and from every deletion path so neither
        terminal nor deleted sessions leak unbounded entries in long-running
        gateway processes. Idempotent, so the two overlapping callers are
        safe. See :mod:`agentos.session.runtime_state`.

        The epoch cache is dropped here rather than in
        :func:`evict_session_runtime_state`, which can only reach
        process-global stores: this one belongs to the manager instance. It has
        to go at the same moment as the rest, because the epoch is a staleness
        marker -- a key that outlives its row hands its epoch to the next
        session created under the same name.
        """
        self._epoch_cache.pop(session_key, None)
        evict_session_runtime_state(session_key, deleted=deleted)

    async def _cancel_task_runtime(self, session_key: str, *, reason: str) -> None:
        """Cancel active/queued runtime tasks for ``session_key``, best effort.

        Runs before a session row is removed so an in-flight turn handler does
        not keep writing to a session that no longer exists. Task runtimes are
        duck-typed across gateway and test composition, so a runtime without
        the keyword-only signature falls back to the positional-free form.
        """
        if self._task_runtime is None:
            return
        try:
            await self._task_runtime.cancel(
                session_key=session_key,
                source=reason,
                reason=reason,
            )
        except TypeError:
            with contextlib.suppress(Exception):
                await self._task_runtime.cancel(session_key=session_key)
        except Exception:
            import structlog as _structlog

            _structlog.get_logger(__name__).warning(
                "session.task_cancel_failed", session_key=session_key, reason=reason
            )

    async def delete(self, session_key: str) -> None:
        """Remove a session: cancel its tasks, evict runtime state, then delete.

        The single removal choke point for maintenance paths. Ordering matters:
        cancelling first stops an in-flight turn from repopulating the very
        runtime state being evicted, and eviction before the storage delete
        keeps the process-global stores from outliving the row.
        """
        session_key = canonicalize_session_key(session_key)
        await self._cancel_task_runtime(session_key, reason="session_delete")
        if self._task_runtime is not None:
            # Whatever worked for it has nobody left to answer to, and a
            # subagent that waited for its children still owes its parent
            # its end: both before the row is gone.
            await end_session_team(
                session_key,
                source="session_delete",
                session_manager=self,
                task_runtime=self._task_runtime,
            )
        self._evict_session_runtime_state(session_key)
        await self._storage.delete_session(session_key)

    async def branch(
        self,
        parent_session_key: str,
        new_session_key: str,
        fork_transcript: bool = False,
        max_fork_tokens: int | None = None,
    ) -> SessionNode:
        """
        Create a child session branched from parent.
        If fork_transcript=True and parent token budget permits, copy parent transcript
        as initial context in the child (forkedFromParent flag set).
        """
        parent_session_key = canonicalize_session_key(parent_session_key)
        new_session_key = canonicalize_session_key(new_session_key)
        parent = await self._storage.get_session(parent_session_key)
        if parent is None:
            raise KeyError(f"Parent session not found: {parent_session_key}")

        now = _now_ms()
        child = SessionNode(
            session_key=new_session_key,
            session_id=str(uuid.uuid4()),
            agent_id=parent.agent_id,
            parent_session_key=parent_session_key,
            spawned_by=parent_session_key,
            spawn_depth=(parent.spawn_depth or 0) + 1,
            created_at=now,
            updated_at=now,
            started_at=now,
            status=SessionStatus.RUNNING,
            model=parent.model,
            model_provider=parent.model_provider,
            channel=parent.channel,
            chat_type=parent.chat_type,
        )

        if fork_transcript:
            parent_entries = await self._storage.get_transcript(parent.session_id)
            parent_summaries = await self._storage.get_all_summaries(parent.session_id)
            parent_context_states = await self._storage.get_context_states(parent_session_key)
            summary_tokens = sum(
                estimate_tokens(summary.summary_text) for summary in parent_summaries
            )
            parent_tokens = sum(e.token_count or 0 for e in parent_entries) + summary_tokens
            if max_fork_tokens is None or parent_tokens <= max_fork_tokens:
                # Copy entries into child session
                await self._storage.copy_compacted_transcript_entries(
                    source_session_id=parent.session_id,
                    target_session_id=child.session_id,
                    target_session_key=new_session_key,
                )
                forked_message_ids: dict[str, str] = {}
                for entry in parent_entries:
                    # Build the forked row from the entry itself so a new
                    # TranscriptEntry column is carried over by default instead
                    # of being dropped by a hand-written field list (#2582).
                    # Only row identity is reset: a fresh primary key and
                    # message_id, and the child session linkage.
                    forked = TranscriptEntry(
                        **entry.model_dump(
                            exclude={"id", "message_id", "session_id", "session_key"}
                        ),
                        session_id=child.session_id,
                        session_key=new_session_key,
                    )
                    forked_message_ids[entry.message_id] = forked.message_id
                    record = forked.provider_messages
                    if isinstance(record, dict) and record.get("input_entry_id"):
                        # The structured record names the user row it replays;
                        # point it at the child's copy of that row.
                        forked.provider_messages = {
                            **record,
                            "input_entry_id": forked_message_ids.get(str(record["input_entry_id"])),
                        }
                    await self._storage.append_transcript_entry(forked)
                for summary in parent_summaries:
                    await self._storage.save_summary(
                        SessionSummary(
                            session_id=child.session_id,
                            session_key=new_session_key,
                            compaction_id=summary.compaction_id,
                            trigger_reason=summary.trigger_reason,
                            summary_text=summary.summary_text,
                            summary_payload=summary.summary_payload,
                            summary_format=summary.summary_format,
                            summary_source=summary.summary_source,
                            coverage_status=summary.coverage_status,
                            missing_obligations=summary.missing_obligations,
                            critical_carry_forward=summary.critical_carry_forward,
                            tokens_before=summary.tokens_before,
                            tokens_after=summary.tokens_after,
                            removed_count=summary.removed_count,
                            kept_count=summary.kept_count,
                            chunk_count=summary.chunk_count,
                            flush_receipt_status=summary.flush_receipt_status,
                            covered_through_id=summary.covered_through_id,
                            created_at=summary.created_at,
                        )
                    )
                for state in parent_context_states:
                    await self._storage.save_context_state(
                        SessionContextState(
                            session_id=child.session_id,
                            session_key=new_session_key,
                            provider=state.provider,
                            model=state.model,
                            state_kind=state.state_kind,
                            payload=state.payload,
                            covered_through_id=state.covered_through_id,
                            created_at=state.created_at,
                            expires_at=state.expires_at,
                            portable=state.portable,
                            cacheable=state.cacheable,
                            valid=state.valid,
                            invalid_reason=state.invalid_reason,
                            schema_version=state.schema_version,
                        )
                    )
                child.forked_from_parent = True

        await self._storage.upsert_session(child)
        return child

    # ── Transcript ───────────────────────────────────────────────────────────

    async def append_message(
        self,
        session_key: str,
        role: str,
        content: str,
        *,
        tool_calls: list[dict[str, Any]] | None = None,
        tool_call_id: str | None = None,
        reasoning_content: str | None = None,
        turn_usage: dict[str, Any] | None = None,
        token_count: int | None = None,
        provenance: dict[str, Any] | None = None,
        provider_messages: dict[str, Any] | None = None,
        replaces_message_id: str | None = None,
        message_id: str | None = None,
    ) -> TranscriptEntry:
        """Append a message to the session transcript and touch updated_at.

        *provider_messages* is the structured record of the provider-facing
        messages an assistant turn appended (``agentos.engine.transcript``);
        it is stored on assistant rows only.

        *replaces_message_id* names a row this one supersedes (the turn's
        in-progress row, see :meth:`write_turn_progress`); it is removed in
        the same transaction as the insert.

        *message_id* gives the row its identity up front and makes the append
        idempotent: when the session already holds a row with that id (an
        earlier attempt committed), nothing is written and the session is not
        touched again. A turn names its reply row this way, so however often
        and from wherever the reply is persisted, it is stored at most once.
        """
        session_key = canonicalize_session_key(session_key)
        node = await self._storage.get_session(session_key)
        if node is None:
            raise KeyError(f"Session not found: {session_key}")

        content = self._maybe_stamp_user_message(role, content)

        entry = TranscriptEntry(
            session_id=node.session_id,
            session_key=session_key,
            role=role,
            content=content,
            tool_calls=tool_calls,
            tool_call_id=tool_call_id,
            reasoning_content=reasoning_content if role == "assistant" else None,
            turn_usage=turn_usage if role == "assistant" else None,
            token_count=token_count,
            provider_messages=provider_messages if role == "assistant" else None,
        )
        if message_id:
            entry.message_id = message_id

        # Apply provenance only if not already set (spec: never overwrite)
        if provenance:
            entry.provenance_kind = provenance.get("kind")
            entry.provenance_origin_session_id = provenance.get("origin_session_id")
            entry.provenance_source_session_key = provenance.get("source_session_key")
            entry.provenance_source_channel = provenance.get("source_channel")
            entry.provenance_source_tool = provenance.get("source_tool")
            # A versioned provenance record is kept whole, for the readers
            # that know its version (history, the UI, a reply path).
            if type(provenance.get("v")) is int:
                entry.provenance_envelope = dict(provenance)

        # Pass the epoch we read from the node so storage can perform an
        # atomic INSERT WHERE epoch=? guard against concurrent resets.
        expected_epoch = node.epoch if node.epoch is not None else 0
        store_kwargs: dict[str, Any] = {"expected_epoch": expected_epoch}
        if replaces_message_id:
            store_kwargs["replaces_message_id"] = replaces_message_id
        if message_id:
            store_kwargs["if_absent"] = True
        inserted = await self._storage.append_transcript_entry(entry, **store_kwargs)
        if message_id and inserted is False:
            # An earlier attempt with this identity already stored the row
            # (and touched the session, or was cut short doing so).
            return entry

        # Only what an append changes: the row as read above may be stale by
        # now (the session was finished meanwhile), and must not be put back.
        await self._storage.touch_session(
            session_key,
            updated_at=_now_ms(),
            added_tokens=token_count if token_count and turn_usage is None else None,
        )
        # Notify memory sync of new message delta
        if self._memory_sync_notify is not None:
            byte_count = len(content.encode("utf-8")) if content else 0
            self._memory_sync_notify(byte_count)
        return entry

    async def write_turn_progress(
        self,
        session_key: str,
        *,
        message_id: str,
        tool_calls: list[dict[str, Any]] | None,
        provider_messages: dict[str, Any],
    ) -> TranscriptEntry:
        """Persist (or replace) the in-progress row of a running turn.

        A turn writes one such row after its tool calls are issued and again
        after their results are in; each write replaces the previous one
        (same *message_id*) atomically, and the turn's final row replaces it
        in turn (``append_message(replaces_message_id=...)``). The row carries
        no text and no usage: readers looking for "the last reply" skip it,
        and usage is rolled up once, by the final row.
        """
        session_key = canonicalize_session_key(session_key)
        node = await self._storage.get_session(session_key)
        if node is None:
            raise KeyError(f"Session not found: {session_key}")
        entry = TranscriptEntry(
            session_id=node.session_id,
            session_key=session_key,
            message_id=message_id,
            role="assistant",
            content="",
            tool_calls=tool_calls,
            provider_messages=provider_messages,
        )
        expected_epoch = node.epoch if node.epoch is not None else 0
        await self._storage.append_transcript_entry(
            entry,
            expected_epoch=expected_epoch,
            replaces_message_id=message_id,
        )
        return entry

    async def remove_message(self, session_key: str, message_id: str) -> bool:
        """Remove a single transcript entry by ``message_id``.

        Used by the gateway to roll back a just-appended user turn when the
        downstream enqueue fails (e.g. ``TaskQueueFullError``). Returns True
        iff a row was actually removed; the caller uses this result to decide
        whether the failure is safe to mark retryable or whether a dirty
        orphan remains.
        """
        session_key = canonicalize_session_key(session_key)
        node = await self._storage.get_session(session_key)
        if node is None:
            return False
        return await self._storage.delete_transcript_entry(node.session_id, message_id)

    async def get_transcript(
        self, session_key: str, limit: int | None = None
    ) -> list[TranscriptEntry]:
        session_key = canonicalize_session_key(session_key)
        node = await self._storage.get_session(session_key)
        if node is None:
            raise KeyError(f"Session not found: {session_key}")
        return await self._storage.get_transcript(node.session_id, limit=limit)

    async def get_recent_transcript(self, session_key: str, n: int) -> list[TranscriptEntry]:
        """Return the n most recent transcript entries, ordered oldest-first.

        `get_transcript(limit=n)` takes its window from the *oldest* end (it
        exists for chronological-from-start reads: full-transcript replay,
        compaction, export), so a caller that wants "recent history" -- most
        of them do -- must not use it once a session's transcript outgrows
        n. This wraps ``SessionStorage.get_recent_transcript``, which already
        windows from the newest end.
        """
        session_key = canonicalize_session_key(session_key)
        node = await self._storage.get_session(session_key)
        if node is None:
            raise KeyError(f"Session not found: {session_key}")
        return await self._storage.get_recent_transcript(node.session_id, n)

    async def read_recent_transcript(self, session_key: str, n: int) -> list[dict[str, Any]]:
        """Return JSON-serializable transcript entries, most recent n only."""
        entries = await self.get_recent_transcript(session_key, n)
        return [entry.model_dump(mode="json") for entry in entries]

    async def record_memory_checkpoint(
        self,
        session_key: str,
        transcript: list[TranscriptEntry] | None = None,
        *,
        turn_id: str | None = None,
        source: str = "session_manager",
    ) -> MemoryDurableReceipt:
        """Persist a durable transcript checkpoint receipt before compaction."""
        from agentos.memory.checkpoint import (
            append_checkpoint_events,
            build_checkpoint_events,
            checkpoint_coverage_hash,
            checkpoint_event_hash,
            checkpoint_turn_id,
            serialize_checkpoint_event,
        )

        session_key = canonicalize_session_key(session_key)
        node = await self._storage.get_session(session_key)
        if node is None:
            raise KeyError(f"Session not found: {session_key}")
        entries = (
            list(transcript)
            if transcript is not None
            else await self._storage.get_transcript(node.session_id)
        )
        if not entries:
            raise ValueError("checkpoint transcript cannot be empty")

        resolved_turn_id = turn_id or checkpoint_turn_id(entries)
        coverage_turn_id = checkpoint_turn_id(entries)
        coverage_hash = checkpoint_coverage_hash(entries)
        coverage_entry_count = len(entries)
        events = build_checkpoint_events(
            session_key=session_key,
            session_id=node.session_id,
            entries=entries,
            source=source,
            turn_id=resolved_turn_id,
        )
        workspace = self._checkpoint_workspace_dir
        event_body_hash = checkpoint_event_hash(
            "\n".join(serialize_checkpoint_event(event) for event in events)
        )
        failure_key = f"checkpoint:{session_key}:{resolved_turn_id}:{event_body_hash}"
        try:
            if workspace is None:
                raise RuntimeError("checkpoint workspace_dir is not configured")
            result = await asyncio.to_thread(append_checkpoint_events, workspace, events)
        except Exception as exc:
            failure_key = f"{failure_key}:failed:{checkpoint_event_hash(str(exc))[:16]}"
            receipt = MemoryDurableReceipt(
                session_key=session_key,
                session_id=node.session_id,
                turn_id=resolved_turn_id,
                scope="checkpoint",
                content_hash=None,
                coverage_turn_id=coverage_turn_id,
                coverage_hash=coverage_hash,
                coverage_entry_count=coverage_entry_count,
                idempotency_key=failure_key,
                status="checkpoint_failed",
                reason=str(exc),
                attempt_count=1,
            )
            try:
                await self._storage.upsert_memory_durable_receipt(receipt)
            except Exception:
                pass
            raise

        receipt = MemoryDurableReceipt(
            session_key=session_key,
            session_id=node.session_id,
            turn_id=resolved_turn_id,
            scope="checkpoint",
            source_path=result.relative_path,
            content_hash=result.content_hash,
            coverage_turn_id=coverage_turn_id,
            coverage_hash=coverage_hash,
            coverage_entry_count=coverage_entry_count,
            idempotency_key=(f"checkpoint:{session_key}:{resolved_turn_id}:{result.content_hash}"),
            status="checkpoint_saved",
            attempt_count=1,
        )
        return await self._storage.upsert_memory_durable_receipt(receipt)

    async def get_canonical_transcript(
        self, session_key: str, limit: int | None = None
    ) -> list[TranscriptEntry]:
        """Return archived compacted rows plus the active transcript tail."""
        session_key = canonicalize_session_key(session_key)
        node = await self._storage.get_session(session_key)
        if node is None:
            raise KeyError(f"Session not found: {session_key}")
        return await self._storage.get_canonical_transcript(node.session_id, limit=limit)

    async def get_summaries(self, session_key: str) -> list[SessionSummary]:
        """Return durable compaction summaries for a session key."""
        session_key = canonicalize_session_key(session_key)
        node = await self._storage.get_session(session_key)
        if node is None:
            raise KeyError(f"Session not found: {session_key}")
        return await self._storage.get_all_summaries(node.session_id)

    async def list_degraded_compactions(
        self,
        *,
        agent_id: str | None = None,
        limit: int = 50,
    ) -> list[SessionSummary]:
        prefix = f"agent:{normalize_agent_id(agent_id)}:" if agent_id else None
        return await self._storage.list_degraded_summaries(
            session_key_prefix=prefix,
            limit=limit,
        )

    async def get_compaction_preimage(self, summary: SessionSummary) -> list[TranscriptEntry]:
        if not summary.compaction_id:
            return []
        return await self._storage.get_compacted_transcript_entries(
            session_id=summary.session_id,
            compaction_id=summary.compaction_id,
        )

    async def mark_compaction_repair_status(
        self,
        summary: SessionSummary,
        status: str,
    ) -> None:
        if summary.id is None:
            return
        await self._storage.update_summary_flush_receipt_status(summary.id, status)

    async def mark_compaction_flush_receipt_status(
        self,
        session_key: str,
        compaction_id: str,
        status: str,
    ) -> int:
        return await self._storage.update_summary_flush_receipt_status_by_compaction(
            session_key=canonicalize_session_key(session_key),
            compaction_id=compaction_id,
            status=status,
        )

    async def save_context_state(self, state: SessionContextState) -> SessionContextState:
        """Persist portable or provider-specific context state."""
        return await self._storage.save_context_state(state)

    async def get_context_states(
        self,
        session_key: str,
        *,
        provider: str | None = None,
        state_kind: str | None = None,
        valid_only: bool = True,
    ) -> list[SessionContextState]:
        """Return context states for a session key without changing replay behavior."""
        return await self._storage.get_context_states(
            session_key,
            provider=provider,
            state_kind=state_kind,
            valid_only=valid_only,
        )

    async def invalidate_context_states(
        self,
        session_key: str,
        *,
        provider: str | None = None,
        state_kind: str | None = None,
        reason: str = "invalidated",
    ) -> int:
        """Mark matching context states invalid while keeping audit history."""
        return await self._storage.invalidate_context_states(
            session_key,
            provider=provider,
            state_kind=state_kind,
            reason=reason,
        )

    @staticmethod
    def _portable_structured_summary_state(
        node: SessionNode, summary: SessionSummary | None
    ) -> SessionContextState | None:
        if (
            summary is None
            or summary.summary_format != "structured_v1"
            or summary.summary_payload is None
        ):
            return None
        payload = dict(summary.summary_payload)
        if summary.compaction_id:
            payload["compaction_id"] = summary.compaction_id
        return SessionContextState(
            session_id=node.session_id,
            session_key=node.session_key,
            provider="portable",
            model=None,
            state_kind="structured_summary_v1",
            payload=payload,
            covered_through_id=summary.covered_through_id,
            portable=True,
            cacheable=True,
        )

    # ── Compaction ───────────────────────────────────────────────────────────

    async def compact(
        self,
        session_key: str,
        context_window_tokens: int,
        config: CompactionConfig | None = None,
        custom_instructions: str | None = None,
        *,
        mutation_context: Callable[[], contextlib.AbstractAsyncContextManager[None]] | None = None,
    ) -> str:
        """
        Compact the session transcript when context is filling up.
        Summarizes older entries, keeps recent ones, stores summary out-of-band.
        Returns the summary string.
        """
        result = await self.compact_with_result(
            session_key,
            context_window_tokens,
            config,
            custom_instructions,
            mutation_context=mutation_context,
        )
        return result.summary if result.removed_count else ""

    async def compaction_skip_reason(
        self,
        session_key: str,
        context_window_tokens: int,
        config: CompactionConfig | None = None,
    ) -> str | None:
        """Why :meth:`compact_with_result` would summarise nothing right now.

        Reads the transcript and makes no model call; ``None`` when a summary
        would be attempted. A missing session is ``None`` too: the compaction
        itself reports it.
        """
        node = await self._storage.get_session(canonicalize_session_key(session_key))
        if node is None:
            return None
        entries = await self._storage.get_transcript(node.session_id)
        return compaction_skip_reason(
            _compaction_entry_payloads(entries),
            context_window_tokens,
            config or CompactionConfig(),
        )

    async def compact_with_result(
        self,
        session_key: str,
        context_window_tokens: int,
        config: CompactionConfig | None = None,
        custom_instructions: str | None = None,
        *,
        compaction_id: str | None = None,
        trigger_reason: str | None = None,
        flush_receipt_status: str | None = None,
        mutation_context: Callable[[], contextlib.AbstractAsyncContextManager[None]] | None = None,
    ) -> CompactionResult:
        """Compact the session transcript and return full compaction metadata."""

        session_key = canonicalize_session_key(session_key)
        async with _session_mutation_context(mutation_context):
            node = await self._storage.get_session(session_key)
            if node is None:
                raise KeyError(f"Session not found: {session_key}")

            entries = await self._storage.get_transcript(node.session_id)
            preimage = _transcript_preimage(entries)
            raw = _compaction_entry_payloads(entries)
            previous = _summary_to_revise(await self._storage.get_all_summaries(node.session_id))

        result = await compact_context(
            CompactionRequest(
                session_id=node.session_id,
                entries=raw,
                context_window_tokens=context_window_tokens,
                config=config or CompactionConfig(),
                custom_instructions=custom_instructions,
                previous_summary=previous.summary_text if previous else None,
                previous_compaction_id=previous.compaction_id if previous else None,
                previous_summary_payload=(
                    dict(previous.summary_payload)
                    if previous is not None and isinstance(previous.summary_payload, dict)
                    else None
                ),
            )
        )

        if result.removed_count == 0:
            return result
        if not result.summary:
            import structlog as _structlog

            _structlog.get_logger(__name__).warning(
                "session_compaction.empty_summary_not_persisted",
                session_key=session_key,
                removed_count=result.removed_count,
            )
            return replace(result, skip_reason=result.skip_reason or "empty_summary")

        async with _session_mutation_context(mutation_context):
            current_node = await self._storage.get_session(session_key)
            if current_node is None:
                raise KeyError(f"Session not found: {session_key}")
            current_entries = await self._storage.get_transcript(current_node.session_id)
            if _transcript_preimage(current_entries) != preimage:
                import structlog as _structlog

                _structlog.get_logger(__name__).warning(
                    "session_compaction.stale_preimage_skipped",
                    session_key=session_key,
                    original_entries=len(entries),
                    current_entries=len(current_entries),
                )
                return replace(
                    result,
                    summary="",
                    kept_entries=_compaction_entry_payloads(current_entries),
                    removed_count=0,
                    chunks_processed=0,
                    summary_source="skipped",
                    skip_reason="stale_preimage",
                    tokens_after=result.tokens_before,
                    remaining_budget_tokens=max(
                        context_window_tokens - result.tokens_before,
                        0,
                    ),
                )

            removed_entries = current_entries[: len(current_entries) - len(result.kept_entries)]
            kept_entries = current_entries[len(removed_entries) :]
            persisted_compaction_id = compaction_id or new_compaction_id()
            summary_record = SessionSummary(
                session_id=current_node.session_id,
                session_key=session_key,
                compaction_id=persisted_compaction_id,
                trigger_reason=trigger_reason,
                summary_text=result.summary,
                summary_payload=result.summary_payload,
                summary_format=result.summary_format,
                summary_source=result.summary_source,
                coverage_status=result.coverage_status,
                missing_obligations=result.missing_obligations,
                critical_carry_forward=result.critical_carry_forward,
                tokens_before=result.tokens_before,
                tokens_after=result.tokens_after,
                removed_count=result.removed_count,
                kept_count=len(kept_entries),
                chunk_count=result.chunks_processed,
                flush_receipt_status=_compaction_flush_status_for_persistence(flush_receipt_status),
                covered_through_id=max((entry.id or 0) for entry in removed_entries)
                if removed_entries
                else 0,
            )
            current_node.compaction_count = (current_node.compaction_count or 0) + 1
            current_node.updated_at = _now_ms()
            context_state = self._portable_structured_summary_state(
                current_node,
                summary_record,
            )
            await self._storage.rewrite_compacted_session(
                node=current_node,
                summary=summary_record,
                entries=kept_entries,
                context_states=[context_state] if context_state is not None else None,
                archived_entries=removed_entries,
            )
        return result

    async def persist_compaction_result(
        self,
        session_key: str,
        summary: str,
        kept_entries: list[dict],
        *,
        compaction_id: str | None = None,
        trigger_reason: str | None = None,
        flush_receipt_status: str | None = None,
        snapshot: TranscriptSnapshot | None = None,
    ) -> TranscriptSnapshot | None:
        """Persist a pre-computed compaction result directly (no LLM re-compaction).

        Called by TurnRunner when Agent emits CompactionEvent. Writes the Agent's
        actual compaction output to DB, avoiding the double-compaction bug that
        would occur if we called compact() (which re-reads DB and re-runs LLM).

        *snapshot* says which persisted rows the agent's history was built
        from. Only those rows are replaced by ``kept_entries`` or archived
        under the summary; anything appended after the snapshot (a queued
        follow-up from ``sessions.send``) is re-appended verbatim -- same
        ``message_id``, content, metadata and order -- and the summary's
        coverage never reaches it. A snapshot whose session or anchor row no
        longer exists is stale and the result is dropped rather than written
        over a transcript the compactor never saw. Without a snapshot the
        whole transcript is treated as seen (legacy callers).

        Returns the snapshot to anchor the next compaction of the same
        in-memory history on, or ``None`` when nothing was persisted.
        """
        session_key = canonicalize_session_key(session_key)
        import structlog as _structlog

        _log = _structlog.get_logger(__name__)

        node = await self._storage.get_session(session_key)
        if node is None:
            _log.warning("persist_compaction.session_not_found", session_key=session_key)
            return None

        entries = await self._storage.get_transcript(node.session_id)
        newer_entries: list[TranscriptEntry] = []
        if snapshot is not None:
            split = (
                _split_at_snapshot(entries, snapshot)
                if snapshot.session_id == node.session_id
                else None
            )
            if split is None:
                _log.warning(
                    "persist_compaction.stale_snapshot_not_persisted",
                    session_key=session_key,
                    snapshot_session_id=snapshot.session_id,
                    session_id=node.session_id,
                    entries=len(entries),
                    kept=len(kept_entries),
                )
                return None
            entries, newer_entries = split
        removed_entries = entries[: max(0, len(entries) - len(kept_entries))]
        preserved_entries = entries[len(removed_entries) :]
        if removed_entries and not summary:
            _log.warning(
                "persist_compaction.empty_summary_not_persisted",
                session_key=session_key,
                removed=len(removed_entries),
                kept=len(kept_entries),
            )
            return None

        # Store summary out-of-band. New compactions must not prepend a
        # transcript system marker because history loading would make that
        # marker provider-visible and cache-hostile.
        summary_record = None
        if summary:
            persisted_compaction_id = compaction_id or new_compaction_id()
            raw_removed_entries = [
                {
                    "id": entry.id,
                    "role": entry.role,
                    "content": entry.content or "",
                    "tool_calls": entry.tool_calls,
                    "tool_call_id": entry.tool_call_id,
                }
                for entry in removed_entries
            ]
            obligations = extract_compaction_obligations(raw_removed_entries)
            structured_summary, coverage = build_structured_summary_from_text(summary, obligations)
            summary_record = SessionSummary(
                session_id=node.session_id,
                session_key=session_key,
                compaction_id=persisted_compaction_id,
                trigger_reason=trigger_reason,
                summary_text=summary,
                summary_payload=structured_summary.model_dump(mode="json"),
                summary_format="structured_v1",
                coverage_status=coverage.status,
                missing_obligations=coverage.missing_obligations,
                critical_carry_forward=coverage.critical_carry_forward,
                removed_count=len(removed_entries),
                kept_count=len(kept_entries),
                flush_receipt_status=_compaction_flush_status_for_persistence(flush_receipt_status),
                covered_through_id=max((entry.id or 0) for entry in removed_entries)
                if removed_entries
                else 0,
            )

        # Insert kept entries, preserving original metadata where possible.
        # A kept row is one of the preserved rows when its message id says
        # so: never because of where it sits, and it is never another
        # session's because of what its text looks like.
        sources = _kept_row_sources(kept_entries, preserved_entries)
        rewritten_entries: list[TranscriptEntry] = []
        for raw, source in zip(kept_entries, sources, strict=True):
            content = raw.get("content", "")
            # The agent's history holds a peer's message inside its frame;
            # the row keeps the text as sent, and its provenance.
            if source is not None and content in (source.content, _as_a_model_reads_it(source)):
                if "provider_messages" in raw:
                    # A between-turns compaction re-records the kept
                    # turn as a ``reset`` record carrying the summary.
                    source.provider_messages = raw["provider_messages"]
                rewritten_entries.append(source)
                continue
            entry = TranscriptEntry(
                session_id=node.session_id,
                session_key=session_key,
                role=raw.get("role", "user"),
                content=content,
                tool_calls=raw.get("tool_calls"),
                tool_call_id=raw.get("tool_call_id"),
                turn_usage=raw.get("turn_usage"),
            )
            if source is not None:
                # Rewritten by the compactor, still whose it was.
                _copy_provenance(source, entry)
                if _is_a_peers(source) and isinstance(content, str):
                    # A row holds the text as sent; its frame is built on reading.
                    entry.content = peer_envelope.text_without_frame(content)
            # A row nothing names is stored as handed back and carries no
            # envelope: anyone can type text that looks like a frame.
            # The transcript is ordered by created_at; a kept row minted now
            # must not sort behind a follow-up that was appended earlier.
            if newer_entries and entry.created_at > newer_entries[0].created_at:
                entry.created_at = newer_entries[0].created_at
            rewritten_entries.append(entry)
        next_snapshot = TranscriptSnapshot(
            session_id=node.session_id,
            through_message_id=rewritten_entries[-1].message_id if rewritten_entries else None,
        )
        # Rows the compactor never saw keep their identity and stay behind
        # the kept tail, exactly where they were appended.
        rewritten_entries.extend(newer_entries)

        node.compaction_count = (node.compaction_count or 0) + 1
        node.updated_at = _now_ms()
        context_state = self._portable_structured_summary_state(node, summary_record)
        await self._storage.rewrite_compacted_session(
            node=node,
            summary=summary_record,
            entries=rewritten_entries,
            context_states=[context_state] if context_state is not None else None,
            archived_entries=removed_entries if summary_record is not None else None,
        )
        _log.info(
            "persist_compaction.done",
            session_key=session_key,
            summary_len=len(summary),
            kept=len(kept_entries),
            preserved_newer=len(newer_entries),
        )
        return next_snapshot

    async def truncate(self, session_key: str, max_messages: int = 20) -> dict:
        """Truncate transcript to the most recent *max_messages* entries.

        Unlike compact() (which summarises via LLM), this is simple count-based cut.
        """
        if max_messages < 0:
            raise ValueError("max_messages must be >= 0")

        session_key = canonicalize_session_key(session_key)
        node = await self._storage.get_session(session_key)
        if node is None:
            raise KeyError(f"Session not found: {session_key}")

        entries = await self._storage.get_transcript(node.session_id)
        before_count = len(entries)

        if before_count <= max_messages:
            return {"truncated": False, "before_count": before_count, "after_count": before_count}

        recent = [] if max_messages == 0 else entries[-max_messages:]
        # Cutting a chat's history locks it too: the unlock was for the chat
        # the person saw.
        end_chat_unlocks(node.session_key)
        await self._storage.delete_transcript(node.session_id)
        for entry in recent:
            await self._storage.append_transcript_entry(entry)

        node.updated_at = _now_ms()
        await self._storage.upsert_session(node)

        return {"truncated": True, "before_count": before_count, "after_count": len(recent)}

    # ── Maintenance ──────────────────────────────────────────────────────────

    async def prune_stale(self, max_age_ms: int) -> int:
        """Delete sessions older than max_age_ms. Returns number pruned.

        The keys are collected up front rather than delegating to
        ``storage.prune_stale_sessions``: that helper deletes inside the
        storage layer and returns only a count, leaving nothing to evict the
        process-global runtime state against.
        """
        cutoff = _now_ms() - max_age_ms
        session_keys = await self._storage.list_stale_session_keys(cutoff)
        for session_key in session_keys:
            await self.delete(session_key)
        return len(session_keys)

    async def cap_entries(self, max_entries: int = 500) -> int:
        """Delete oldest sessions beyond max_entries. Returns number deleted."""
        total = await self._storage.count_sessions()
        if total <= max_entries:
            return 0
        sessions = await self._storage.list_sessions(limit=total)
        # sorted by updated_at asc — oldest first
        to_delete = sorted(sessions, key=lambda s: s.updated_at)[: total - max_entries]
        for s in to_delete:
            await self.delete(s.session_key)
        return len(to_delete)

    async def archive(self, session_key: str) -> None:
        """Put a session away: it stays readable and takes no new message.

        Its ``status`` is left alone: that is how its last run ended.
        """
        await self.set_lifecycle(session_key, SessionLifecycle.ARCHIVED)

    async def set_lifecycle(self, session_key: str, lifecycle: str) -> None:
        """Open, archive or close a session. Raises ``KeyError`` when it is gone."""
        session_key = canonicalize_session_key(session_key)
        lifecycle = SessionLifecycle(lifecycle)
        was = await self._lifecycle_of(session_key)
        if not await self._storage.set_session_lifecycle(session_key, lifecycle):
            raise KeyError(f"Session not found: {session_key}")
        await self._lifecycle_changed(session_key, lifecycle, was=was)

    async def is_open(self, session_key: str) -> bool:
        """Whether the session exists and still takes messages."""
        node = await self._storage.get_session(canonicalize_session_key(session_key))
        return node is not None and node.lifecycle == SessionLifecycle.OPEN
