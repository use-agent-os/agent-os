"""Async database operations for sessions using aiosqlite + SQLModel."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sqlite3
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from enum import Enum
from functools import wraps
from itertools import product
from typing import Any, Concatenate, Literal

from agentos.compat import aiosqlite
from agentos.session.keys import canonicalize_session_key, normalize_agent_id
from agentos.session.models import (
    AgentTaskRecord,
    AgentTaskStatus,
    MemoryDurableReceipt,
    SessionContextState,
    SessionNode,
    SessionStatus,
    SessionSummary,
    TranscriptEntry,
)
from agentos.session.turn_write import TurnWriteRefusedError, TurnWriteToken
from agentos.session.work_change_tables import WORK_CHANGE_DDL
from agentos.session.work_tables import WORK_DDL

log = logging.getLogger(__name__)


def _serialized_write[**P, R](
    method: Callable[Concatenate[SessionStorage, P], Awaitable[R]],
) -> Callable[Concatenate[SessionStorage, P], Awaitable[R]]:
    """Hold transaction ownership for a complete mutating storage call."""

    @wraps(method)
    async def wrapped(self: SessionStorage, /, *args: P.args, **kwargs: P.kwargs) -> R:
        async with self._exclusive_write():
            return await method(self, *args, **kwargs)

    return wrapped


class StaleEpochError(Exception):
    """Raised when a write is rejected because the session epoch has advanced."""


def _turn_write_refusal(entry: TranscriptEntry) -> str:
    return (
        f"Write of {entry.role} row {entry.message_id} for {entry.session_key} "
        "refused: its turn ended before the row was committed"
    )


#: ``agent_tasks.details`` key of a child run's report to its parent
#: (:meth:`SessionStorage.record_child_report`).
CHILD_REPORT_KEY = "parent_report"


# Bumped whenever the schema is widened or narrowed via migration.
# Version 2 added the epoch column. Version 3 added transcript reasoning replay.
# Version 4 added transcript turn usage metadata.
# Version 5 added structured compaction summary metadata.
# Version 6 added portable/provider context state records.
# Version 7 added archived transcript rows for canonical recovery after compaction.
# Version 8 added the projects table and sessions.project_id.
# Version 9 added sessions.pinned_at.
# Version 10 added sessions.lifecycle.
# Version 11 retires session projects.
SCHEMA_VERSION = 11

# SQLite CREATE statements derived from SQLModel metadata
_CREATE_SESSIONS = """
CREATE TABLE IF NOT EXISTS sessions (
    session_key TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    started_at INTEGER,
    ended_at INTEGER,
    runtime_ms INTEGER,
    last_channel TEXT,
    last_to TEXT,
    last_account_id TEXT,
    last_thread_id TEXT,
    delivery_context TEXT,
    model TEXT,
    model_provider TEXT,
    provider_override TEXT,
    model_override TEXT,
    auth_profile_override TEXT,
    auth_profile_override_source TEXT,
    context_tokens INTEGER,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens_fresh INTEGER NOT NULL DEFAULT 0,
    estimated_cost_usd REAL NOT NULL DEFAULT 0.0,
    total_cost_usd REAL NOT NULL DEFAULT 0.0,
    billed_cost_usd REAL NOT NULL DEFAULT 0.0,
    estimated_cost_component_usd REAL NOT NULL DEFAULT 0.0,
    cost_source TEXT NOT NULL DEFAULT 'none',
    missing_cost_entries INTEGER NOT NULL DEFAULT 0,
    cache_read INTEGER NOT NULL DEFAULT 0,
    cache_write INTEGER NOT NULL DEFAULT 0,
    compaction_count INTEGER NOT NULL DEFAULT 0,
    session_file TEXT,
    spawned_by TEXT,
    parent_session_key TEXT,
    forked_from_parent INTEGER NOT NULL DEFAULT 0,
    spawn_depth INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'running',
    lifecycle TEXT NOT NULL DEFAULT 'open',
    chat_type TEXT NOT NULL DEFAULT 'unknown',
    thinking_level TEXT,
    fast_mode INTEGER NOT NULL DEFAULT 0,
    verbose_level TEXT,
    reasoning_level TEXT,
    send_policy TEXT NOT NULL DEFAULT 'allow',
    queue_mode TEXT NOT NULL DEFAULT 'steer',
    label TEXT,
    display_name TEXT,
    channel TEXT,
    group_id TEXT,
    subject TEXT,
    pinned_at INTEGER,
    origin TEXT,
    agent_id TEXT NOT NULL DEFAULT 'main',
    schema_version INTEGER NOT NULL DEFAULT 1,
    epoch INTEGER NOT NULL DEFAULT 0
)
"""

#: Closes the subagents killed before ``sessions.lifecycle`` existed (V024).
# A coding-harness session (``agent:<id>:acp:<run>``) is not closed by a killed
# turn: it is resumed by the next message. It is closed when its ``origin``
# says an operator closed it, as ``agentos.acp.manager.origin_is_closed`` reads
# it (a finished one-shot run carries ``closed`` without a reason and is idle).
_ACP_SESSION_KEY_LIKE = "agent:%:acp:%"
_BACKFILL_SESSION_LIFECYCLE = (
    "UPDATE sessions SET lifecycle = 'closed' "
    "WHERE status = 'killed' AND spawned_by IS NOT NULL AND spawned_by != '' "
    f"AND session_key NOT LIKE '{_ACP_SESSION_KEY_LIKE}'"
)
_BACKFILL_ACP_SESSION_LIFECYCLE = (
    "UPDATE sessions SET lifecycle = 'closed' "
    f"WHERE session_key LIKE '{_ACP_SESSION_KEY_LIKE}' AND json_valid(origin) "
    "AND json_extract(origin, '$.closed') "
    "AND (COALESCE(json_extract(origin, '$.closed_reason'), '') != '' "
    "OR COALESCE(json_extract(origin, '$.mode'), '') != 'oneshot' "
    "OR status = 'killed')"
)

# ``sessions.children``: one parent's children in spawn order. Same DDL as
# migrations/V018__sessions_spawned_by_index.py.
_CREATE_IDX_SESSIONS_SPAWNED_BY = (
    "CREATE INDEX IF NOT EXISTS idx_sessions_spawned_by ON sessions(spawned_by, created_at)"
)

_CREATE_TRANSCRIPT = """
CREATE TABLE IF NOT EXISTS transcript_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    session_key TEXT NOT NULL,
    message_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT,
    tool_calls TEXT,
    tool_call_id TEXT,
    reasoning_content TEXT,
    turn_usage TEXT,
    created_at INTEGER NOT NULL,
    token_count INTEGER,
    provenance_kind TEXT,
    provenance_origin_session_id TEXT,
    provenance_source_session_key TEXT,
    provenance_source_channel TEXT,
    provenance_source_tool TEXT,
    schema_version INTEGER NOT NULL DEFAULT 1,
    provider_messages TEXT,
    provenance_envelope TEXT,
    idempotency_key TEXT
)
"""

_CREATE_IDX_TRANSCRIPT_SESSION = (
    "CREATE INDEX IF NOT EXISTS idx_transcript_session_id ON transcript_entries(session_id)"
)
_CREATE_IDX_TRANSCRIPT_KEY = (
    "CREATE INDEX IF NOT EXISTS idx_transcript_session_key ON transcript_entries(session_key)"
)

_CREATE_COMPACTED_TRANSCRIPT = """
CREATE TABLE IF NOT EXISTS compacted_transcript_entries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    session_key TEXT NOT NULL,
    compaction_id TEXT,
    compaction_index INTEGER,
    original_entry_id INTEGER,
    message_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT,
    tool_calls TEXT,
    tool_call_id TEXT,
    reasoning_content TEXT,
    turn_usage TEXT,
    created_at INTEGER NOT NULL,
    token_count INTEGER,
    provenance_kind TEXT,
    provenance_origin_session_id TEXT,
    provenance_source_session_key TEXT,
    provenance_source_channel TEXT,
    provenance_source_tool TEXT,
    archived_at INTEGER NOT NULL,
    schema_version INTEGER NOT NULL DEFAULT 1,
    provider_messages TEXT,
    provenance_envelope TEXT,
    idempotency_key TEXT
)
"""

_CREATE_IDX_COMPACTED_TRANSCRIPT_SESSION = """
CREATE INDEX IF NOT EXISTS idx_compacted_transcript_session_id
ON compacted_transcript_entries(session_id)
"""

_CREATE_IDX_COMPACTED_TRANSCRIPT_KEY = """
CREATE INDEX IF NOT EXISTS idx_compacted_transcript_session_key
ON compacted_transcript_entries(session_key)
"""

# FTS5 full-text search on transcript content.
#
# The index is built with the ``trigram`` tokenizer, not the default
# ``unicode61``. ``unicode61`` turns a run of CJK characters into one token,
# so ``数据库迁移计划`` was findable only by that exact run and never by
# ``迁移计划`` inside it -- and nothing on the query side can split a token the
# index never split (#2897). Trigrams index every three-character window, so a
# query term matches wherever it occurs: inside a CJK run, inside a longer
# Latin word (``migrat`` in ``migration``), case-insensitively. The price is
# that a term shorter than three characters matches nothing through the
# index; ``search_transcript`` answers those with a plain scan instead.
#
# ``trigram`` needs SQLite 3.34 (2020-12). An older library keeps the previous
# tokenizer and the previous limits rather than failing to open the database.
_FTS_TOKENIZER = "trigram" if sqlite3.sqlite_version_info >= (3, 34, 0) else "unicode61"
_FTS_MIN_INDEXED_TERM_CHARS = 3 if _FTS_TOKENIZER == "trigram" else 1
_FTS_MAX_TERMS = 20

_CREATE_TRANSCRIPT_FTS = f"""
CREATE VIRTUAL TABLE IF NOT EXISTS transcript_fts
USING fts5(content, content=transcript_entries, content_rowid=id, tokenize='{_FTS_TOKENIZER}')
"""

_DROP_TRANSCRIPT_FTS = "DROP TABLE IF EXISTS transcript_fts"
_DROP_FTS_TRIGGERS = (
    "DROP TRIGGER IF EXISTS transcript_fts_ai",
    "DROP TRIGGER IF EXISTS transcript_fts_ad",
    "DROP TRIGGER IF EXISTS transcript_fts_au",
)
_REBUILD_TRANSCRIPT_FTS = "INSERT INTO transcript_fts(transcript_fts) VALUES ('rebuild')"

_CREATE_FTS_TRIGGER_INSERT = """
CREATE TRIGGER IF NOT EXISTS transcript_fts_ai AFTER INSERT ON transcript_entries BEGIN
    INSERT INTO transcript_fts(rowid, content) VALUES (new.id, new.content);
END
"""

_CREATE_FTS_TRIGGER_DELETE = """
CREATE TRIGGER IF NOT EXISTS transcript_fts_ad AFTER DELETE ON transcript_entries BEGIN
    INSERT INTO transcript_fts(transcript_fts, rowid, content)
    VALUES ('delete', old.id, old.content);
END
"""

_CREATE_FTS_TRIGGER_UPDATE = """
CREATE TRIGGER IF NOT EXISTS transcript_fts_au AFTER UPDATE ON transcript_entries BEGIN
    INSERT INTO transcript_fts(transcript_fts, rowid, content)
    VALUES ('delete', old.id, old.content);
    INSERT INTO transcript_fts(rowid, content) VALUES (new.id, new.content);
END
"""

_CREATE_SUMMARIES = """
CREATE TABLE IF NOT EXISTS session_summaries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    session_key TEXT NOT NULL,
    compaction_index INTEGER NOT NULL DEFAULT 0,
    compaction_id TEXT,
    trigger_reason TEXT,
    summary_text TEXT NOT NULL,
    summary_payload TEXT,
    summary_format TEXT NOT NULL DEFAULT 'text',
    summary_source TEXT NOT NULL DEFAULT 'unknown',
    coverage_status TEXT NOT NULL DEFAULT 'unknown',
    missing_obligations TEXT,
    critical_carry_forward TEXT,
    tokens_before INTEGER,
    tokens_after INTEGER,
    removed_count INTEGER NOT NULL DEFAULT 0,
    kept_count INTEGER NOT NULL DEFAULT 0,
    chunk_count INTEGER NOT NULL DEFAULT 0,
    flush_receipt_status TEXT NOT NULL DEFAULT 'unknown',
    covered_through_id INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    schema_version INTEGER NOT NULL DEFAULT 1
)
"""

_CREATE_IDX_SUMMARIES = (
    "CREATE INDEX IF NOT EXISTS idx_summaries_session_id ON session_summaries(session_id)"
)

_CREATE_CONTEXT_STATES = """
CREATE TABLE IF NOT EXISTS session_context_states (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL,
    session_key TEXT NOT NULL,
    provider TEXT NOT NULL DEFAULT 'portable',
    model TEXT,
    state_kind TEXT NOT NULL,
    payload TEXT NOT NULL DEFAULT '{}',
    covered_through_id INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    expires_at INTEGER,
    portable INTEGER NOT NULL DEFAULT 0,
    cacheable INTEGER NOT NULL DEFAULT 0,
    valid INTEGER NOT NULL DEFAULT 1,
    invalid_reason TEXT,
    schema_version INTEGER NOT NULL DEFAULT 1
)
"""

_CREATE_IDX_CONTEXT_STATES_SESSION = """
CREATE INDEX IF NOT EXISTS idx_context_states_session_id
ON session_context_states(session_id)
"""

_CREATE_IDX_CONTEXT_STATES_KEY_VALID = """
CREATE INDEX IF NOT EXISTS idx_context_states_key_valid
ON session_context_states(session_key, valid, state_kind, provider)
"""

_CREATE_AGENT_TASKS = """
CREATE TABLE IF NOT EXISTS agent_tasks (
    task_id TEXT PRIMARY KEY,
    session_key TEXT NOT NULL,
    agent_id TEXT NOT NULL DEFAULT 'main',
    source_kind TEXT NOT NULL,
    queue_mode TEXT NOT NULL,
    run_kind TEXT NOT NULL DEFAULT 'default',
    status TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    started_at INTEGER,
    finished_at INTEGER,
    terminal_reason TEXT,
    error_class TEXT,
    error_message TEXT,
    details TEXT,
    schema_version INTEGER NOT NULL DEFAULT 1
)
"""

_CREATE_IDX_AGENT_TASKS_SESSION_STATUS = """
CREATE INDEX IF NOT EXISTS idx_agent_tasks_session_status
ON agent_tasks(session_key, status)
"""

_CREATE_IDX_AGENT_TASKS_STATUS_UPDATED = """
CREATE INDEX IF NOT EXISTS idx_agent_tasks_status_updated
ON agent_tasks(status, updated_at)
"""

# One goal per session (``agentos.goals``): the whole record as a JSON blob,
# so the goal's shape can grow without a migration. Rows go with their session
# (``delete_session``). Same DDL as migrations/V017__session_goals.py.
_CREATE_SESSION_GOALS = """
CREATE TABLE IF NOT EXISTS session_goals (
    session_key TEXT PRIMARY KEY,
    goal TEXT NOT NULL,
    updated_at INTEGER NOT NULL
)
"""

# Outbox of parent wakes for subagent spawn groups (gateway/subagent_wakes.py).
# One row per group: ``awaiting`` once the parent closed the group while
# children still ran, ``pending`` until the task runtime accepted the wake,
# then ``delivered``; ``dropped`` when it was given up on or must not happen.
# Same DDL as migrations/V015__subagent_wakes.py.
#
# Nothing reads or writes it any more: a wake is a ``turn_deliveries`` row of
# kind ``subagent_wake`` (migrations/V027__subagent_wakes_to_turn_deliveries.py
# copied the rows over). The table stays so that migration can be rolled back.
_CREATE_SUBAGENT_WAKES = """
CREATE TABLE IF NOT EXISTS subagent_wakes (
    group_key TEXT PRIMARY KEY,
    parent_session_key TEXT NOT NULL,
    parent_task_id TEXT,
    state TEXT NOT NULL DEFAULT 'pending',
    message TEXT NOT NULL DEFAULT '',
    provenance TEXT NOT NULL DEFAULT '{}',
    payloads TEXT NOT NULL DEFAULT '[]',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at INTEGER NOT NULL DEFAULT 0,
    reason TEXT,
    last_error TEXT,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
)
"""

_CREATE_IDX_SUBAGENT_WAKES_DUE = """
CREATE INDEX IF NOT EXISTS idx_subagent_wakes_due
ON subagent_wakes(state, next_attempt_at)
"""

# Setup proposals an agent filed for the operator to approve (agents/setup_ops.py,
# gateway/setup_proposals.py). Same DDL as migrations/V019__setup_proposals.py plus
# V020's ``requires_console`` column and V021's ``kind`` / ``revert_of`` / ``reverted_by``.
# JSON columns hold the operations, the diff, the risk notes, the requester, the
# decider and the result; ``content_hash`` is what an approval must present.
_CREATE_SETUP_PROPOSALS = """
CREATE TABLE IF NOT EXISTS setup_proposals (
    id TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'pending',
    summary TEXT NOT NULL,
    operations TEXT NOT NULL DEFAULT '[]',
    changes TEXT NOT NULL DEFAULT '[]',
    risks TEXT NOT NULL DEFAULT '[]',
    affected TEXT NOT NULL DEFAULT '{}',
    requester TEXT NOT NULL DEFAULT '{}',
    requester_agent_id TEXT NOT NULL DEFAULT '',
    requires_console INTEGER NOT NULL DEFAULT 0,
    kind TEXT NOT NULL DEFAULT 'proposal',
    revert_of TEXT,
    reverted_by TEXT,
    base_revision TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    decided_at INTEGER,
    decided_by TEXT,
    result TEXT,
    updated_at INTEGER NOT NULL
)
"""

_CREATE_IDX_SETUP_PROPOSALS_STATUS = """
CREATE INDEX IF NOT EXISTS idx_setup_proposals_status
ON setup_proposals(requester_agent_id, status, expires_at)
"""

_SETUP_PROPOSAL_COLUMNS = (
    "id",
    "status",
    "summary",
    "operations",
    "changes",
    "risks",
    "affected",
    "requester",
    "requester_agent_id",
    "requires_console",
    "kind",
    "revert_of",
    "reverted_by",
    "base_revision",
    "content_hash",
    "created_at",
    "expires_at",
    "decided_at",
    "decided_by",
    "result",
    "updated_at",
)
_CREATE_IDX_SETUP_PROPOSALS_REVERT = """
CREATE INDEX IF NOT EXISTS idx_setup_proposals_revert_of
ON setup_proposals(revert_of)
"""

# Browsers the operator unlocked and the gateway remembers (gateway/operator_proofs.py).
# Same DDL as migrations/V022__operator_proofs.py. Only the SHA-256 of a proof is stored.
_CREATE_OPERATOR_PROOFS = """
CREATE TABLE IF NOT EXISTS operator_proofs (
    id TEXT PRIMARY KEY,
    digest TEXT NOT NULL UNIQUE,
    label TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL,
    last_used_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL
)
"""

_OPERATOR_PROOF_COLUMNS = ("id", "digest", "label", "created_at", "last_used_at", "expires_at")

# "Needs you" inbox items the operator marked read (gateway/activity_inbox.py), and the
# operator's line notes on a session's changes. Same DDL as
# migrations/V028__activity_inbox_and_diff_notes.py.
_CREATE_ACTIVITY_READS = """
CREATE TABLE IF NOT EXISTS activity_reads (
    item_id TEXT PRIMARY KEY,
    read_at INTEGER NOT NULL
)
"""
_CREATE_SESSION_DIFF_NOTES = """
CREATE TABLE IF NOT EXISTS session_diff_notes (
    session_key TEXT PRIMARY KEY,
    notes TEXT NOT NULL DEFAULT '[]',
    updated_at INTEGER NOT NULL
)
"""

_SETUP_PROPOSAL_JSON_COLUMNS = frozenset(
    {"operations", "changes", "risks", "affected", "requester", "decided_by", "result"}
)

# Outbox of results one session's turn owes another session
# (session_messaging/outbox.py). One row per delivery, whatever the client
# (``kind``): ``awaiting`` while the result does not exist yet, ``pending``
# until the destination accepted it, then ``delivered``; ``claimed`` when the
# waiter took it itself, ``dropped`` when it was given up on or must not
# happen. ``staged_at`` is when the result was written; while a sender holds a
# pending row, ``next_attempt_at`` is when its hold lapses and ``lease_owner``
# the process holding it. Rows go with the session they are owed to
# (``delete_session``); a deleted source takes only its finished rows, so a
# result still owed outlives the session that produced it. Finished rows are
# pruned after a while (``prune_turn_deliveries``).
# Same DDL as migrations/V023__turn_deliveries.py.
_CREATE_TURN_DELIVERIES = """
CREATE TABLE IF NOT EXISTS turn_deliveries (
    delivery_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    source_session_key TEXT NOT NULL,
    source_task_id TEXT,
    dest_session_key TEXT NOT NULL,
    dest_session_id TEXT,
    dest_task_id TEXT,
    state TEXT NOT NULL DEFAULT 'pending',
    payload TEXT NOT NULL DEFAULT '{}',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at INTEGER NOT NULL DEFAULT 0,
    reason TEXT,
    last_error TEXT,
    lease_owner TEXT,
    staged_at INTEGER,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
)
"""

_CREATE_IDX_TURN_DELIVERIES_DUE = """
CREATE INDEX IF NOT EXISTS idx_turn_deliveries_due
ON turn_deliveries(kind, state, next_attempt_at)
"""

_CREATE_IDX_TURN_DELIVERIES_SOURCE = """
CREATE INDEX IF NOT EXISTS idx_turn_deliveries_source
ON turn_deliveries(kind, source_task_id)
"""

_CREATE_IDX_TURN_DELIVERIES_DEST = """
CREATE INDEX IF NOT EXISTS idx_turn_deliveries_dest
ON turn_deliveries(kind, dest_session_key, state)
"""

# How many messages each exchange between sessions has seen, so a fan-out
# stops at ``[session_access] max_exchange_messages`` across restarts. Same DDL
# as migrations/V026__peer_conversations.py.
_CREATE_PEER_CONVERSATIONS = """
CREATE TABLE IF NOT EXISTS peer_conversations (
    conversation_id TEXT PRIMARY KEY,
    messages INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
)
"""

_TURN_DELIVERY_COLUMNS = (
    "delivery_id",
    "kind",
    "source_session_key",
    "source_task_id",
    "dest_session_key",
    "dest_session_id",
    "dest_task_id",
    "state",
    "payload",
    "attempts",
    "next_attempt_at",
    "reason",
    "last_error",
    "lease_owner",
    "staged_at",
    "created_at",
    "updated_at",
)
_TURN_DELIVERY_UPDATABLE = frozenset(
    {
        "state",
        "payload",
        "attempts",
        "next_attempt_at",
        "reason",
        "last_error",
        "lease_owner",
        "staged_at",
        "updated_at",
    }
)
# Parameters: (dest_session_key, source_session_key).
_DELETE_TURN_DELIVERIES_OF_SESSION = (
    "DELETE FROM turn_deliveries WHERE dest_session_key = ? "
    "OR (source_session_key = ? AND state IN ('delivered', 'dropped', 'claimed'))"
)

_CREATE_MEMORY_DURABLE_RECEIPTS = """
CREATE TABLE IF NOT EXISTS memory_durable_receipts (
    receipt_id TEXT PRIMARY KEY,
    session_key TEXT NOT NULL,
    session_id TEXT NOT NULL,
    turn_id TEXT,
    scope TEXT NOT NULL,
    source_path TEXT,
    target_path TEXT,
    content_hash TEXT,
    coverage_turn_id TEXT,
    coverage_hash TEXT,
    coverage_entry_count INTEGER,
    idempotency_key TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL,
    reason TEXT,
    attempt_count INTEGER NOT NULL DEFAULT 0,
    next_retry_at_ms INTEGER,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    schema_version INTEGER NOT NULL DEFAULT 1
)
"""

_CREATE_IDX_MEMORY_DURABLE_RECEIPTS_SESSION = (
    "CREATE INDEX IF NOT EXISTS idx_memory_durable_receipts_session "
    "ON memory_durable_receipts(session_key, status, created_at)"
)

_CREATE_IDX_MEMORY_DURABLE_RECEIPTS_COVERAGE = (
    "CREATE INDEX IF NOT EXISTS idx_memory_durable_receipts_coverage "
    "ON memory_durable_receipts("
    "session_key, session_id, scope, status, coverage_turn_id, coverage_hash, "
    "coverage_entry_count"
    ")"
)

_CREATE_EPOCH_ROLLBACK_TRIGGER = """
CREATE TRIGGER IF NOT EXISTS prevent_epoch_rollback
BEFORE UPDATE OF epoch ON sessions
WHEN NEW.epoch < OLD.epoch
BEGIN
    SELECT RAISE(ABORT, 'epoch can only increase');
END
"""

_SQLITE_VARIABLE_CHUNK_SIZE = 900
#: The statuses a task ends in (``list_finished_agent_tasks``).
_TERMINAL_AGENT_TASK_STATUSES = tuple(
    status.value
    for status in AgentTaskStatus
    if status not in (AgentTaskStatus.QUEUED, AgentTaskStatus.RUNNING)
)


def _now_ms() -> int:
    return int(datetime.now(UTC).timestamp() * 1000)


_WORD_RE = re.compile(r"\w+")
_TOKENIZE_RE = re.compile(r"tokenize\s*=\s*['\"]?\s*([A-Za-z0-9_]+)", re.IGNORECASE)
#: Characters of context kept on each side of the first matching term.
_SNIPPET_RADIUS = 160


def _fts_tokenizer_of(ddl: str) -> str:
    """The tokenizer named in a stored ``CREATE VIRTUAL TABLE ... fts5`` DDL.

    FTS5's default is ``unicode61``, which is what an index created without a
    ``tokenize`` option -- every database from before #2897 -- is using.
    """
    match = _TOKENIZE_RE.search(ddl)
    return match.group(1).lower() if match else "unicode61"


def _escape_like(term: str) -> str:
    """Make *term* literal inside a ``LIKE ... ESCAPE '\\'`` pattern."""
    return term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _like_case_forms(term: str) -> list[str]:
    """Every case form of a short *term*, because ``LIKE`` folds only ASCII.

    SQLite's ``LIKE`` is case-insensitive for ASCII and case-*sensitive* for
    every other character, so the scan that answers terms below the trigram
    floor found ``БД`` only when the user typed those exact capitals, while
    the index path folds the whole Unicode range -- #2897's own ``db`` example
    works in either case precisely because it is ASCII. Terms reach here only
    when they are shorter than ``_FTS_MIN_INDEXED_TERM_CHARS``, so enumerating
    the per-character forms is bounded at four patterns, and collapses to one
    for a caseless script.
    """
    if not term:
        return []
    per_char = [list(dict.fromkeys((ch, ch.lower(), ch.upper()))) for ch in term]
    return list(dict.fromkeys("".join(combo) for combo in product(*per_char)))


def _snippet_around(content: str, terms: list[str], radius: int = _SNIPPET_RADIUS) -> str:
    """Cut *content* around the first occurrence of any of *terms*.

    Every occurrence inside the window is wrapped in ``>>>``/``<<<`` and a
    cut edge is marked with ``...``, the shape FTS5's own ``snippet()``
    produced before. Built here rather than in SQL because ``snippet()``
    counts its window in tokens -- under ``trigram`` that is three-character
    windows, so its 64-token ceiling is about 70 characters of context -- and
    because the ``LIKE`` path has no ``snippet()`` at all. A term that bm25
    matched but the pattern cannot find (it cannot happen for literal terms,
    but the fallback costs nothing) yields the head of the entry.
    """
    if not content:
        return ""
    head = content[: radius * 2]
    if len(content) > len(head):
        head += "..."
    ordered = sorted((t for t in terms if t), key=len, reverse=True)
    if not ordered:
        return head
    pattern = re.compile("|".join(re.escape(t) for t in ordered), re.IGNORECASE)
    first = pattern.search(content)
    if first is None:
        return head
    start = max(0, first.start() - radius)
    end = min(len(content), first.end() + radius)
    window = pattern.sub(lambda m: f">>>{m.group(0)}<<<", content[start:end])
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(content) else ""
    return f"{prefix}{window}{suffix}"


def _serialize(value: Any) -> Any:
    """Serialize dict/list fields to JSON string for SQLite TEXT columns."""
    if isinstance(value, dict | list):
        return json.dumps(value)
    if isinstance(value, bool):
        return int(value)
    return value


def _deserialize_row(row: dict[str, Any]) -> dict[str, Any]:
    """Deserialize JSON text fields back to Python objects."""
    json_fields = {
        "delivery_context",
        "tool_calls",
        "provider_messages",
        "provenance_envelope",
        "turn_usage",
        "origin",
        "details",
        "summary_payload",
        "missing_obligations",
        "critical_carry_forward",
        "payload",
    }
    bool_fields = {
        "total_tokens_fresh",
        "forked_from_parent",
        "fast_mode",
        "portable",
        "cacheable",
        "valid",
    }
    result = {}
    for k, v in row.items():
        if k in json_fields and isinstance(v, str):
            try:
                result[k] = json.loads(v)
            except (json.JSONDecodeError, TypeError):
                result[k] = None
        elif k in bool_fields:
            result[k] = bool(v)
        else:
            result[k] = v
    return result


#: The ``agent_tasks`` columns an activity timeline event needs (no error
#: message, no details), with the ``rowid`` as ``row``.
_TIMELINE_TASK_COLUMNS = (
    "rowid AS row, task_id, session_key, agent_id, run_kind, status, created_at, "
    "updated_at, started_at, finished_at, terminal_reason, error_class"
)


class SessionStorage:
    """Low-level async SQLite operations for session persistence."""

    def __init__(
        self,
        db_path: str = ":memory:",
    ) -> None:
        self._db_path = db_path
        self._conn: Any | None = None
        self._write_lock = asyncio.Lock()
        self._removal_listener: Callable[[SessionNode], Awaitable[Any]] | None = None

    async def connect(self) -> None:
        self._conn = await aiosqlite.connect(self._db_path)
        self._conn.row_factory = aiosqlite.Row
        # Answers with a row: read to its end, or it blocks the first commit.
        await aiosqlite.run_to_end(self._conn, "PRAGMA journal_mode=WAL")
        await self._conn.execute("PRAGMA foreign_keys=ON")
        await self._initialize_schema()

    @classmethod
    async def open(cls, db_path: str) -> SessionStorage:
        storage = cls(str(db_path))
        await storage.connect()
        return storage

    async def close(self) -> None:
        if self._conn:
            await self._conn.close()
            self._conn = None

    async def _initialize_schema(self) -> None:
        assert self._conn is not None
        await self._conn.execute(_CREATE_SESSIONS)
        await self._conn.execute(_CREATE_TRANSCRIPT)
        await self._conn.execute(_CREATE_IDX_TRANSCRIPT_SESSION)
        await self._conn.execute(_CREATE_IDX_TRANSCRIPT_KEY)
        await self._conn.execute(_CREATE_COMPACTED_TRANSCRIPT)
        await self._conn.execute(_CREATE_IDX_COMPACTED_TRANSCRIPT_SESSION)
        await self._conn.execute(_CREATE_IDX_COMPACTED_TRANSCRIPT_KEY)
        await self._conn.execute(_CREATE_SUMMARIES)
        await self._conn.execute(_CREATE_IDX_SUMMARIES)
        await self._conn.execute(_CREATE_CONTEXT_STATES)
        await self._conn.execute(_CREATE_IDX_CONTEXT_STATES_SESSION)
        await self._conn.execute(_CREATE_IDX_CONTEXT_STATES_KEY_VALID)
        await self._conn.execute(_CREATE_AGENT_TASKS)
        await self._conn.execute(_CREATE_IDX_AGENT_TASKS_SESSION_STATUS)
        await self._conn.execute(_CREATE_IDX_AGENT_TASKS_STATUS_UPDATED)
        await self._conn.execute(_CREATE_SUBAGENT_WAKES)
        await self._conn.execute(_CREATE_SESSION_GOALS)
        await self._conn.execute(_CREATE_IDX_SUBAGENT_WAKES_DUE)
        await self._conn.execute(_CREATE_SETUP_PROPOSALS)
        await self._conn.execute(_CREATE_IDX_SETUP_PROPOSALS_STATUS)
        await self._conn.execute(_CREATE_OPERATOR_PROOFS)
        await self._conn.execute(_CREATE_ACTIVITY_READS)
        await self._conn.execute(_CREATE_SESSION_DIFF_NOTES)
        await self._conn.execute(_CREATE_TURN_DELIVERIES)
        await self._conn.execute(_CREATE_IDX_TURN_DELIVERIES_DUE)
        await self._conn.execute(_CREATE_IDX_TURN_DELIVERIES_SOURCE)
        await self._conn.execute(_CREATE_IDX_TURN_DELIVERIES_DEST)
        await self._conn.execute(_CREATE_PEER_CONVERSATIONS)
        await self._conn.execute(_CREATE_MEMORY_DURABLE_RECEIPTS)
        await self._conn.execute(_CREATE_IDX_MEMORY_DURABLE_RECEIPTS_SESSION)
        for statement in (*WORK_DDL, *WORK_CHANGE_DDL):
            await self._conn.execute(statement)
        # FTS5 full-text search index + auto-sync triggers
        await self._conn.execute(_CREATE_TRANSCRIPT_FTS)
        await self._conn.execute(_CREATE_FTS_TRIGGER_INSERT)
        await self._conn.execute(_CREATE_FTS_TRIGGER_DELETE)
        await self._conn.execute(_CREATE_FTS_TRIGGER_UPDATE)
        # Hard DB-level guarantee: epoch can never decrease via UPDATE.
        await self._conn.execute(_CREATE_EPOCH_ROLLBACK_TRIGGER)
        await self._conn.commit()
        # Migrate older databases — add the epoch column if missing.
        await self._migrate_epoch_column()
        await self._migrate_transcript_fts_tokenizer()
        await self._migrate_transcript_reasoning_content_column()
        await self._migrate_transcript_turn_usage_column()
        await self._migrate_transcript_provider_messages_column()
        await self._migrate_transcript_provenance_envelope_column()
        await self._migrate_transcript_idempotency_key_column()
        await self._migrate_summary_metadata_columns()
        await self._migrate_memory_durable_receipt_coverage_columns()
        await self._retire_projects()
        await self._migrate_session_pinned_at_column()
        await self._migrate_session_lifecycle_column()
        await self._migrate_setup_proposals_requires_console_column()
        await self._migrate_setup_proposals_revert_columns()
        async with self._conn.execute("PRAGMA table_info(sessions)") as cur:
            session_columns = {row[1] for row in await cur.fetchall()}
        if {"spawned_by", "created_at"} <= session_columns:
            await self._conn.execute(_CREATE_IDX_SESSIONS_SPAWNED_BY)
        await self._conn.execute(_CREATE_IDX_MEMORY_DURABLE_RECEIPTS_COVERAGE)
        await self._conn.commit()
        await self.mark_abandoned_agent_tasks()
        await self.finish_reported_running_children()

    async def _migrate_epoch_column(self) -> None:
        """Idempotently add the epoch column to an existing sessions table.

        Uses PRAGMA table_info to detect whether the column is already present.
        If absent, ALTER TABLE adds it with DEFAULT 0, then any NULL rows
        (should not exist but guarded anyway) are set to 0.
        """
        assert self._conn is not None
        async with self._conn.execute("PRAGMA table_info(sessions)") as cur:
            columns = [row[1] for row in await cur.fetchall()]
        if "epoch" not in columns:
            await self._conn.execute(
                "ALTER TABLE sessions ADD COLUMN epoch INTEGER NOT NULL DEFAULT 0"
            )
            await self._conn.commit()
        # Defensive: zero-out any NULL epoch rows left by a partial migration.
        async with self._conn.execute("SELECT COUNT(*) FROM sessions WHERE epoch IS NULL") as cur:
            row = await cur.fetchone()
        null_count = row[0] if row else 0
        if null_count > 0:
            await self._conn.execute("UPDATE sessions SET epoch = 0 WHERE epoch IS NULL")
            await self._conn.commit()

    async def _migrate_transcript_fts_tokenizer(self) -> None:
        """Rebuild ``transcript_fts`` when it was created with another tokenizer.

        ``CREATE VIRTUAL TABLE IF NOT EXISTS`` leaves an existing index alone,
        so a database from before the switch to ``trigram`` keeps its
        ``unicode61`` index -- and its inability to find anything inside a
        CJK run -- forever. The tokenizer is part of the stored DDL, so it is
        read back from ``sqlite_master``; a mismatch drops the index and its
        triggers, recreates them, and rebuilds the index from
        ``transcript_entries`` (an external-content table, so nothing but the
        index is touched). One pass over the transcript, once.
        """
        assert self._conn is not None
        async with self._conn.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'transcript_fts'"
        ) as cur:
            row = await cur.fetchone()
        if row is None or not row[0]:
            return
        if _fts_tokenizer_of(str(row[0])) == _FTS_TOKENIZER:
            return
        for statement in _DROP_FTS_TRIGGERS:
            await self._conn.execute(statement)
        await self._conn.execute(_DROP_TRANSCRIPT_FTS)
        await self._conn.execute(_CREATE_TRANSCRIPT_FTS)
        await self._conn.execute(_CREATE_FTS_TRIGGER_INSERT)
        await self._conn.execute(_CREATE_FTS_TRIGGER_DELETE)
        await self._conn.execute(_CREATE_FTS_TRIGGER_UPDATE)
        await self._conn.execute(_REBUILD_TRANSCRIPT_FTS)
        await self._conn.commit()
        async with self._conn.execute("SELECT COUNT(*) FROM transcript_entries") as cur:
            count_row = await cur.fetchone()
        log.info(
            "transcript_fts rebuilt with the %s tokenizer (%d entries)",
            _FTS_TOKENIZER,
            int(count_row[0]) if count_row else 0,
        )

    async def _migrate_transcript_reasoning_content_column(self) -> None:
        """Idempotently add assistant reasoning replay storage to transcripts."""
        assert self._conn is not None
        async with self._conn.execute("PRAGMA table_info(transcript_entries)") as cur:
            columns = [row[1] for row in await cur.fetchall()]
        if "reasoning_content" not in columns:
            await self._conn.execute(
                "ALTER TABLE transcript_entries ADD COLUMN reasoning_content TEXT"
            )
            await self._conn.commit()

    async def _migrate_transcript_turn_usage_column(self) -> None:
        """Idempotently add per-turn usage metadata storage to transcripts."""
        assert self._conn is not None
        async with self._conn.execute("PRAGMA table_info(transcript_entries)") as cur:
            columns = [row[1] for row in await cur.fetchall()]
        if "turn_usage" not in columns:
            await self._conn.execute("ALTER TABLE transcript_entries ADD COLUMN turn_usage TEXT")
            await self._conn.commit()

    async def _migrate_transcript_provider_messages_column(self) -> None:
        """Idempotently add the structured provider-message record column.

        Old rows keep ``NULL`` and load through the legacy reconstruction;
        new assistant rows carry the exact provider-facing messages.
        """
        assert self._conn is not None
        for table in ("transcript_entries", "compacted_transcript_entries"):
            async with self._conn.execute(f"PRAGMA table_info({table})") as cur:
                columns = [row[1] for row in await cur.fetchall()]
            if "provider_messages" not in columns:
                await self._conn.execute(f"ALTER TABLE {table} ADD COLUMN provider_messages TEXT")
                await self._conn.commit()

    async def _migrate_transcript_provenance_envelope_column(self) -> None:
        """Idempotently add the versioned provenance record of an input row.

        Same column as migrations/V025__transcript_provenance_envelope.py. Old
        rows keep ``NULL``: their provenance is the five ``provenance_*``
        columns alone.
        """
        assert self._conn is not None
        for table in ("transcript_entries", "compacted_transcript_entries"):
            async with self._conn.execute(f"PRAGMA table_info({table})") as cur:
                columns = [row[1] for row in await cur.fetchall()]
            if "provenance_envelope" not in columns:
                await self._conn.execute(f"ALTER TABLE {table} ADD COLUMN provenance_envelope TEXT")
                await self._conn.commit()

    async def _migrate_transcript_idempotency_key_column(self) -> None:
        """Idempotently add the ``chat.send`` idempotency key to transcripts.

        Same column as migrations/V030__transcript_idempotency_key.py. Old
        rows keep ``NULL``: they were written without a key to echo.
        """
        assert self._conn is not None
        for table in ("transcript_entries", "compacted_transcript_entries"):
            async with self._conn.execute(f"PRAGMA table_info({table})") as cur:
                columns = [row[1] for row in await cur.fetchall()]
            if "idempotency_key" not in columns:
                await self._conn.execute(f"ALTER TABLE {table} ADD COLUMN idempotency_key TEXT")
                await self._conn.commit()

    async def _migrate_summary_metadata_columns(self) -> None:
        """Idempotently add structured compaction summary metadata columns."""
        assert self._conn is not None
        async with self._conn.execute("PRAGMA table_info(session_summaries)") as cur:
            columns = {row[1] for row in await cur.fetchall()}
        additions = {
            "compaction_id": "ALTER TABLE session_summaries ADD COLUMN compaction_id TEXT",
            "trigger_reason": "ALTER TABLE session_summaries ADD COLUMN trigger_reason TEXT",
            "summary_payload": "ALTER TABLE session_summaries ADD COLUMN summary_payload TEXT",
            "summary_format": (
                "ALTER TABLE session_summaries ADD COLUMN "
                "summary_format TEXT NOT NULL DEFAULT 'text'"
            ),
            "summary_source": (
                "ALTER TABLE session_summaries ADD COLUMN "
                "summary_source TEXT NOT NULL DEFAULT 'unknown'"
            ),
            "coverage_status": (
                "ALTER TABLE session_summaries ADD COLUMN "
                "coverage_status TEXT NOT NULL DEFAULT 'unknown'"
            ),
            "missing_obligations": (
                "ALTER TABLE session_summaries ADD COLUMN missing_obligations TEXT"
            ),
            "critical_carry_forward": (
                "ALTER TABLE session_summaries ADD COLUMN critical_carry_forward TEXT"
            ),
            "tokens_before": "ALTER TABLE session_summaries ADD COLUMN tokens_before INTEGER",
            "tokens_after": "ALTER TABLE session_summaries ADD COLUMN tokens_after INTEGER",
            "removed_count": (
                "ALTER TABLE session_summaries ADD COLUMN removed_count INTEGER NOT NULL DEFAULT 0"
            ),
            "kept_count": (
                "ALTER TABLE session_summaries ADD COLUMN kept_count INTEGER NOT NULL DEFAULT 0"
            ),
            "chunk_count": (
                "ALTER TABLE session_summaries ADD COLUMN chunk_count INTEGER NOT NULL DEFAULT 0"
            ),
            "flush_receipt_status": (
                "ALTER TABLE session_summaries ADD COLUMN "
                "flush_receipt_status TEXT NOT NULL DEFAULT 'unknown'"
            ),
        }
        changed = False
        for column, sql in additions.items():
            if column not in columns:
                await self._conn.execute(sql)
                changed = True
        if changed:
            await self._conn.commit()

    async def _migrate_memory_durable_receipt_coverage_columns(self) -> None:
        """Idempotently add deterministic checkpoint coverage metadata columns."""
        assert self._conn is not None
        async with self._conn.execute("PRAGMA table_info(memory_durable_receipts)") as cur:
            columns = {row[1] for row in await cur.fetchall()}
        additions = {
            "coverage_turn_id": (
                "ALTER TABLE memory_durable_receipts ADD COLUMN coverage_turn_id TEXT"
            ),
            "coverage_hash": ("ALTER TABLE memory_durable_receipts ADD COLUMN coverage_hash TEXT"),
            "coverage_entry_count": (
                "ALTER TABLE memory_durable_receipts ADD COLUMN coverage_entry_count INTEGER"
            ),
        }
        changed = False
        for column, sql in additions.items():
            if column not in columns:
                await self._conn.execute(sql)
                changed = True
        if changed:
            await self._conn.commit()

    async def _retire_projects(self) -> None:
        """Retire legacy projects on databases opened without yoyo."""
        assert self._conn is not None
        async with self._conn.execute("PRAGMA table_info(sessions)") as cur:
            columns = [row[1] for row in await cur.fetchall()]
        if "project_id" in columns:
            await self._conn.execute("DROP INDEX IF EXISTS idx_sessions_project")
            await self._conn.execute("DROP INDEX IF EXISTS ix_sessions_project_id")
            await self._conn.execute("ALTER TABLE sessions DROP COLUMN project_id")
        await self._conn.execute("DROP TABLE IF EXISTS projects")
        await self._conn.commit()

    async def _migrate_setup_proposals_requires_console_column(self) -> None:
        """Idempotently add ``requires_console`` to a table V019 created without it."""
        assert self._conn is not None
        async with self._conn.execute("PRAGMA table_info(setup_proposals)") as cur:
            columns = [row[1] for row in await cur.fetchall()]
        if columns and "requires_console" not in columns:
            await self._conn.execute(
                "ALTER TABLE setup_proposals ADD COLUMN requires_console INTEGER NOT NULL DEFAULT 0"
            )
            await self._conn.commit()

    async def _migrate_setup_proposals_revert_columns(self) -> None:
        """Idempotently add ``kind``, ``revert_of`` and ``reverted_by`` (V021)."""
        assert self._conn is not None
        async with self._conn.execute("PRAGMA table_info(setup_proposals)") as cur:
            columns = [row[1] for row in await cur.fetchall()]
        if not columns:
            return
        for name, ddl in (
            ("kind", "kind TEXT NOT NULL DEFAULT 'proposal'"),
            ("revert_of", "revert_of TEXT"),
            ("reverted_by", "reverted_by TEXT"),
        ):
            if name not in columns:
                await self._conn.execute(f"ALTER TABLE setup_proposals ADD COLUMN {ddl}")
        await self._conn.execute(_CREATE_IDX_SETUP_PROPOSALS_REVERT)
        await self._conn.commit()

    async def _migrate_session_pinned_at_column(self) -> None:
        """Idempotently add the pin timestamp column to sessions."""
        assert self._conn is not None
        async with self._conn.execute("PRAGMA table_info(sessions)") as cur:
            columns = [row[1] for row in await cur.fetchall()]
        if "pinned_at" not in columns:
            await self._conn.execute("ALTER TABLE sessions ADD COLUMN pinned_at INTEGER")
            await self._conn.commit()

    async def _migrate_session_lifecycle_column(self) -> None:
        """Idempotently add ``sessions.lifecycle`` and close the killed subagents.

        Before the column, ``status='killed'`` on a spawned session was the
        only mark of one ended for good (``subagents kill``, a cascade); those
        become ``closed``. Every other row is ``open``: a killed root session
        was a stopped turn, and takes messages again. A coding-harness session
        is closed when its ``origin`` says an operator closed it.

        The column and the backfill are one transaction: the backfill runs
        only when the column is added, so a crash between the two must not
        leave the column without it.
        """
        assert self._conn is not None
        async with self._conn.execute("PRAGMA table_info(sessions)") as cur:
            columns = [row[1] for row in await cur.fetchall()]
        if "lifecycle" in columns:
            return
        await self._conn.commit()
        await self._conn.execute("BEGIN IMMEDIATE")
        try:
            await self._conn.execute(
                "ALTER TABLE sessions ADD COLUMN lifecycle TEXT NOT NULL DEFAULT 'open'"
            )
            if {"status", "spawned_by"} <= set(columns):
                await self._conn.execute(_BACKFILL_SESSION_LIFECYCLE)
            if {"status", "origin"} <= set(columns):
                await self._conn.execute(_BACKFILL_ACP_SESSION_LIFECYCLE)
            await self._conn.commit()
        except BaseException:
            await self._conn.rollback()
            raise

    async def finish_reported_running_children(self) -> int:
        """End the subagent rows left ``running`` after their run was reported.

        A gateway from before ``lifecycle`` set a reported subagent's row back
        to ``running`` for a message sent to it later; one that stopped in the
        middle of that turn left the row there. Nothing writes such a row any
        more (a later turn leaves the record of the run alone), so it would
        hold one of its parent's child slots for good. Run at connect, after
        the unfinished tasks of the previous process were marked abandoned: a
        reported run with no turn left is over.
        """
        assert self._conn is not None
        async with self._conn.execute("PRAGMA table_info(sessions)") as cur:
            columns = {row[1] for row in await cur.fetchall()}
        if not {"status", "spawned_by", "ended_at", "updated_at"} <= columns:
            return 0
        async with self._conn.execute(
            "SELECT session_key FROM sessions WHERE status = 'running' "
            "AND spawned_by IS NOT NULL AND spawned_by != '' "
            f"AND session_key NOT LIKE '{_ACP_SESSION_KEY_LIKE}'"
        ) as cur:
            running = [str(row[0]) for row in await cur.fetchall()]
        ended = 0
        for session_key in running:
            if not await self._child_reports(session_key):
                continue
            async with self._conn.execute(
                "SELECT 1 FROM agent_tasks WHERE session_key = ? AND status IN (?, ?) LIMIT 1",
                (session_key, AgentTaskStatus.QUEUED, AgentTaskStatus.RUNNING),
            ) as cur:
                if await cur.fetchone() is not None:
                    continue
            done = await self._conn.execute(
                "UPDATE sessions SET status = 'done', ended_at = COALESCE(ended_at, updated_at) "
                "WHERE session_key = ? AND status = 'running'",
                (session_key,),
            )
            ended += int(done.rowcount or 0)
        if ended:
            await self._conn.commit()
            log.info("Ended %d reported subagent session(s) left running", ended)
        return ended

    @property
    def conn(self) -> Any:
        if self._conn is None:
            raise RuntimeError("Storage not connected. Call connect() first.")
        return self._conn

    @asynccontextmanager
    async def _exclusive_write(self) -> AsyncIterator[None]:
        """Hold the write lock for one write; undo what it left when it does not end.

        Every write goes through here (:func:`_serialized_write` and
        :meth:`transaction`), so the connection is outside a transaction
        whenever the lock is free.
        """
        async with self._write_lock:
            try:
                yield
            except BaseException:
                await self._discard_open_write()
                raise

    async def _discard_open_write(self) -> None:
        """Roll back, and return only once the database has done it.

        Not guarded by ``in_transaction``: a cancelled writer leaves its
        statement with the database thread, and when that thread has not run
        it yet the connection still reads as idle -- the transaction opens a
        moment later, with nobody left to end it. The connection runs its calls
        in order, so the rollback comes after that statement whatever it did,
        and with no transaction open it does nothing.

        A cancellation that arrives meanwhile does not cut the rollback short:
        the caller still holds the write lock, and the next writer must not get
        it before the connection is clean. It is raised once the rollback ended.
        A rollback that fails is logged, so the write's own error is the one
        that is raised.
        """
        if self._conn is None:
            return
        rollback = asyncio.ensure_future(self._conn.rollback())
        cancelled: asyncio.CancelledError | None = None
        while not rollback.done():
            try:
                await asyncio.wait({rollback})
            except asyncio.CancelledError as exc:
                cancelled = exc
        if not rollback.cancelled() and (error := rollback.exception()) is not None:
            log.warning("Rollback of an unfinished session write failed: %s", error)
        if cancelled is not None:
            raise cancelled

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[Any]:
        """Several statements as one write: all of them, or none when the block raises.

        Holds the lock every write of this class holds, so nothing else commits
        in between. For stores kept in modules of their own.
        """
        async with self._exclusive_write():
            if not self.conn.in_transaction:
                await self.conn.execute("BEGIN IMMEDIATE")
            yield self.conn
            await self.conn.commit()

    # ── Session CRUD ────────────────────────────────────────────────────────

    @_serialized_write
    async def upsert_session(self, node: SessionNode) -> None:
        node.session_key = canonicalize_session_key(node.session_key)
        node.agent_id = normalize_agent_id(node.agent_id)
        data = node.model_dump()
        cols = list(data.keys())
        placeholders = ", ".join("?" for _ in cols)
        updates = _session_snapshot_updates(cols)
        values = [_serialize(data[c]) for c in cols]
        sql = (
            f"INSERT INTO sessions ({', '.join(cols)}) VALUES ({placeholders}) "
            f"ON CONFLICT(session_key) DO UPDATE SET {updates}"
        )
        await self.conn.execute(sql, values)
        await self.conn.commit()

    @_serialized_write
    async def update_session_fields(
        self,
        session_key: str,
        fields: dict[str, Any],
        *,
        expected_session_id: str | None = None,
    ) -> bool:
        """Write only *fields* of a session row; ``False`` when it is not there.

        A targeted UPDATE rather than :meth:`upsert_session`, for the same
        reason as :meth:`touch_session`: the rest of the row stays as the
        other writers made it. With *expected_session_id* the identity
        check is part of the statement, so a same-key reset that lands
        between the caller's read and this write cannot be overwritten by
        values computed for the session that was reset away: the update
        simply matches no row.
        """
        session_key = canonicalize_session_key(session_key)
        columns = [name for name in fields if name in SessionNode.model_fields]
        if not columns:
            return False
        assignments = ", ".join(f"{name} = ?" for name in columns)
        values = [
            _serialize(fields[name].value if isinstance(fields[name], Enum) else fields[name])
            for name in columns
        ]
        sql = f"UPDATE sessions SET {assignments} WHERE session_key = ?"
        values.append(session_key)
        if expected_session_id is not None:
            sql += " AND session_id = ?"
            values.append(expected_session_id)
        cur = await self.conn.execute(sql, values)
        await self.conn.commit()
        return bool(cur.rowcount)

    @_serialized_write
    async def set_session_pinned_at(self, session_key: str, pinned_at: int | None) -> bool:
        """Write only the pin column; ``False`` when no such session exists.

        A targeted UPDATE rather than :meth:`upsert_session`: pinning is a
        list-arrangement mark, so it must not bump ``updated_at`` (the row
        would jump to "just now") nor rewrite the rest of the row from a
        snapshot a running turn may have changed since it was read.
        """
        session_key = canonicalize_session_key(session_key)
        cur = await self.conn.execute(
            "UPDATE sessions SET pinned_at = ? WHERE session_key = ?",
            (pinned_at, session_key),
        )
        await self.conn.commit()
        return bool(cur.rowcount)

    @_serialized_write
    async def set_session_origin_key(self, session_key: str, key: str, value: Any) -> bool:
        """Write one top-level key of a session's ``origin``; ``False`` when it is gone.

        A targeted UPDATE like :meth:`set_session_pinned_at`: the rest of the
        row (and of ``origin``) is left as the other writers made it, and
        ``updated_at`` is not bumped. *value* ``None`` removes the key.
        """
        if not key or not key.replace("_", "").isalnum():
            raise ValueError(f"invalid origin key {key!r}")
        session_key = canonicalize_session_key(session_key)
        path = f"$.{key}"
        if value is None:
            cur = await self.conn.execute(
                "UPDATE sessions SET origin = json_remove(origin, ?) "
                "WHERE session_key = ? AND origin IS NOT NULL",
                (path, session_key),
            )
        else:
            cur = await self.conn.execute(
                "UPDATE sessions SET origin = json_set(COALESCE(origin, '{}'), ?, json(?)) "
                "WHERE session_key = ?",
                (path, json.dumps(value), session_key),
            )
        await self.conn.commit()
        return bool(cur.rowcount)

    @_serialized_write
    async def set_session_lifecycle(self, session_key: str, lifecycle: str) -> bool:
        """Write only ``lifecycle``; ``False`` when no such session exists.

        A targeted UPDATE like :meth:`set_session_pinned_at`: closing or
        archiving a session says nothing about its last run, so ``status``,
        the run times and ``updated_at`` stay as they are.
        """
        session_key = canonicalize_session_key(session_key)
        cur = await self.conn.execute(
            "UPDATE sessions SET lifecycle = ? WHERE session_key = ?",
            (str(lifecycle), session_key),
        )
        await self.conn.commit()
        return bool(cur.rowcount)

    @_serialized_write
    async def touch_session(
        self, session_key: str, *, updated_at: int, added_tokens: int | None = None
    ) -> bool:
        """Record a new transcript row on the session; ``False`` when it is gone.

        A targeted UPDATE rather than :meth:`upsert_session`: an append that
        read the row before another writer finished the session must not put
        its old ``status`` back (a child's report lands on its parent's
        transcript while the parent itself is being ended).
        """
        session_key = canonicalize_session_key(session_key)
        if added_tokens:
            cur = await self.conn.execute(
                "UPDATE sessions SET updated_at = ?, total_tokens = total_tokens + ?, "
                "total_tokens_fresh = 0 WHERE session_key = ?",
                (updated_at, added_tokens, session_key),
            )
        else:
            cur = await self.conn.execute(
                "UPDATE sessions SET updated_at = ? WHERE session_key = ?",
                (updated_at, session_key),
            )
        await self.conn.commit()
        return bool(cur.rowcount)

    @_serialized_write
    async def finish_session(
        self,
        session_key: str,
        *,
        status: str,
        ended_at: int,
        runtime_ms: int | None,
        lifecycle: str | None = None,
    ) -> bool:
        """Write a session's end, and only that; ``False`` when it is gone.

        A targeted UPDATE for the same reason as :meth:`touch_session`: the
        rest of the row may have changed since the caller read it (a
        coding-harness turn records its ``last_turn`` while it is killed).
        ``runtime_ms`` is left as it is when ``None``, and so is ``lifecycle``:
        an end that also closes the session writes both in this one statement.
        """
        session_key = canonicalize_session_key(session_key)
        cur = await self.conn.execute(
            "UPDATE sessions SET status = ?, ended_at = ?, updated_at = ?, "
            "runtime_ms = COALESCE(?, runtime_ms), lifecycle = COALESCE(?, lifecycle) "
            "WHERE session_key = ?",
            (
                str(status),
                ended_at,
                ended_at,
                runtime_ms,
                str(lifecycle) if lifecycle is not None else None,
                session_key,
            ),
        )
        await self.conn.commit()
        return bool(cur.rowcount)

    async def get_session(self, session_key: str) -> SessionNode | None:
        session_key = canonicalize_session_key(session_key)
        async with self.conn.execute(
            "SELECT * FROM sessions WHERE session_key = ?", (session_key,)
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            return None
        return SessionNode(**_deserialize_row(dict(row)))

    async def get_session_by_id(self, session_id: str) -> SessionNode | None:
        """Return the session whose current transcript id is exactly *session_id*."""
        if not session_id:
            return None
        async with self.conn.execute(
            "SELECT * FROM sessions WHERE session_id = ? LIMIT 1", (session_id,)
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            return None
        return SessionNode(**_deserialize_row(dict(row)))

    async def list_sessions(
        self,
        agent_id: str | None = None,
        status: str | None = None,
        limit: int = 100,
        offset: int = 0,
        spawned_by: str | None = None,
    ) -> list[SessionNode]:
        clauses: list[str] = []
        params: list[Any] = []
        if agent_id is not None:
            clauses.append("agent_id = ?")
            params.append(normalize_agent_id(agent_id))
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        if spawned_by is not None:
            clauses.append("spawned_by = ?")
            params.append(canonicalize_session_key(spawned_by))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params += [limit, offset]
        sql = f"SELECT * FROM sessions {where} ORDER BY updated_at DESC LIMIT ? OFFSET ?"
        async with self.conn.execute(sql, params) as cur:
            rows = await cur.fetchall()
        return [SessionNode(**_deserialize_row(dict(r))) for r in rows]

    async def list_sessions_by_key_glob(
        self, pattern: str, *, after: str = "", limit: int = 500
    ) -> list[SessionNode]:
        """Sessions whose key matches the SQL ``GLOB`` *pattern* (case-sensitive).

        Ordered by key, starting after *after*: pass the last key of one page
        to get the next, which stays correct while rows of earlier pages are
        deleted.
        """
        sql = (
            "SELECT * FROM sessions WHERE session_key GLOB ? AND session_key > ? "
            "ORDER BY session_key ASC LIMIT ?"
        )
        async with self.conn.execute(sql, (pattern, after, limit)) as cur:
            rows = await cur.fetchall()
        return [SessionNode(**_deserialize_row(dict(r))) for r in rows]

    async def list_running_spawned_sessions(
        self, *, updated_since_ms: int, limit: int = 500
    ) -> list[SessionNode]:
        """Spawned sessions still ``running``, touched since *updated_since_ms*.

        Oldest first, so a child comes before the children it spawned.
        """
        sql = (
            "SELECT * FROM sessions WHERE status = ? AND spawned_by IS NOT NULL "
            "AND spawned_by != '' AND updated_at >= ? "
            "ORDER BY created_at ASC, session_key ASC LIMIT ?"
        )
        params = (str(SessionStatus.RUNNING), updated_since_ms, limit)
        async with self.conn.execute(sql, params) as cur:
            rows = await cur.fetchall()
        return [SessionNode(**_deserialize_row(dict(r))) for r in rows]

    async def list_child_sessions(
        self, parent_key: str, *, limit: int = 100, offset: int = 0
    ) -> list[SessionNode]:
        """Sessions spawned by ``parent_key`` in spawn order (oldest first).

        Unlike :meth:`list_sessions` (newest ``updated_at`` first) the order
        does not move while children run, so ``offset`` pages are stable.
        """
        sql = (
            "SELECT * FROM sessions WHERE spawned_by = ? "
            "ORDER BY created_at ASC, session_key ASC LIMIT ? OFFSET ?"
        )
        params = (canonicalize_session_key(parent_key), limit, offset)
        async with self.conn.execute(sql, params) as cur:
            rows = await cur.fetchall()
        return [SessionNode(**_deserialize_row(dict(r))) for r in rows]

    async def list_spawned_children(
        self, parent_key: str, *, limit: int = 500
    ) -> list[SessionNode]:
        """Sessions ``parent_key`` spawned, newest ``updated_at`` first, in one query.

        A row whose ``spawned_by`` is ``parent_key``, or a legacy row with no
        ``spawned_by`` linked only by ``parent_session_key``: the link the
        gateway's session access admits as a child.
        """
        parent = canonicalize_session_key(parent_key)
        sql = (
            "SELECT * FROM sessions WHERE spawned_by = ? OR "
            "((spawned_by IS NULL OR spawned_by = '') AND parent_session_key = ?) "
            "ORDER BY updated_at DESC LIMIT ?"
        )
        async with self.conn.execute(sql, (parent, parent, limit)) as cur:
            rows = await cur.fetchall()
        return [SessionNode(**_deserialize_row(dict(r))) for r in rows]

    async def find_retry_of(self, session_key: str, spawned_by: str) -> str | None:
        """The session *spawned_by* started as a retry of *session_key*, if any.

        Read from the retry's own ``origin.attempt.retry_of``, written when its
        row was created: it outlasts the ``superseded_by`` mark on the previous
        attempt's row, which a whole-row write can lose. A retry whose spawn
        failed (``attempt.released``) does not count.
        """
        sql = (
            "SELECT session_key FROM sessions WHERE spawned_by = ? AND "
            "(CASE WHEN json_valid(origin) "
            "THEN json_extract(origin, '$.attempt.retry_of') END) = ? AND "
            "NOT COALESCE(CASE WHEN json_valid(origin) "
            "THEN json_extract(origin, '$.attempt.released') END, 0) "
            "ORDER BY created_at ASC LIMIT 1"
        )
        params = (canonicalize_session_key(spawned_by), canonicalize_session_key(session_key))
        async with self.conn.execute(sql, params) as cur:
            row = await cur.fetchone()
        return str(row[0]) if row else None

    async def list_unfinished_superseded_sessions(self, *, limit: int = 500) -> list[SessionNode]:
        """Attempts marked superseded whose successor was never named, oldest first.

        The boot sweep's input (:func:`agentos.session.attempts.unfinished_mark`
        says which of these are stranded): a claim persists the mark before
        the spawn's outcome and the finish names the successor session, so a
        mark without that name is a retry that was still starting when the
        process ended, a finish whose row write failed, or a release whose
        clearing write failed. A failed spawn's own released row is excluded.
        """
        sql = (
            "SELECT * FROM sessions WHERE json_valid(origin) AND "
            "json_extract(origin, '$.attempt.superseded_by') IS NOT NULL AND "
            "json_extract(origin, '$.attempt.superseded_by') != 'released' AND "
            "json_extract(origin, '$.attempt.superseded_by_session') IS NULL AND "
            "NOT COALESCE(json_extract(origin, '$.attempt.released'), 0) "
            "ORDER BY created_at ASC, session_key ASC LIMIT ?"
        )
        async with self.conn.execute(sql, (limit,)) as cur:
            rows = await cur.fetchall()
        return [SessionNode(**_deserialize_row(dict(r))) for r in rows]

    async def count_child_sessions(self, parent_key: str) -> int:
        """How many sessions ``parent_key`` spawned."""
        sql = "SELECT COUNT(*) FROM sessions WHERE spawned_by = ?"
        async with self.conn.execute(sql, (canonicalize_session_key(parent_key),)) as cur:
            row = await cur.fetchone()
        return int(row[0]) if row else 0

    async def list_pinned_sessions(self, agent_id: str | None = None) -> list[SessionNode]:
        """Every pinned session, oldest pin first (the order they were pinned).

        *agent_id* narrows it to that agent's pins.
        """
        clause = ""
        params: list[Any] = []
        if agent_id is not None:
            clause = " AND agent_id = ?"
            params.append(normalize_agent_id(agent_id))
        sql = (
            f"SELECT * FROM sessions WHERE pinned_at IS NOT NULL{clause} "
            "ORDER BY pinned_at ASC, session_key ASC"
        )
        async with self.conn.execute(sql, params) as cur:
            rows = await cur.fetchall()
        return [SessionNode(**_deserialize_row(dict(r))) for r in rows]

    def attach_removal_listener(
        self, listener: Callable[[SessionNode], Awaitable[Any]] | None
    ) -> None:
        """Attach what is told of every session removed: ``listener(node)``.

        For what a session keeps outside this database (files). Every removal
        ends in :meth:`delete_session` -- ``sessions.delete``, the manager's
        delete, prune and cap, the cron reaper -- so one listener here sees them
        all. It is called once the row is gone, never for a removal that failed,
        and outside the write lock. An error it raises is logged: the session is
        already removed.
        """
        self._removal_listener = listener

    async def delete_session(self, session_key: str) -> None:
        """Delete a session with everything stored under it, then tell the listener."""
        session = await self._delete_session_rows(session_key)
        listener = self._removal_listener
        if session is None or listener is None:
            return
        try:
            await listener(session)
        except Exception:  # noqa: BLE001 - the session is gone, whatever this left
            log.warning(
                "Cleanup after removing session %s failed", session.session_key, exc_info=True
            )

    async def removed_session_in_use(self, session_key: str, session_id: str) -> bool:
        """Whether a remaining session may still need the files of a removed one.

        True when the id is a session's again, when a session forked from it or
        spawned by it remains (it has the parent's rows, or was given its files),
        and when any stored conversation names its attachment directory
        (``transcripts/<session_id>``). Reads every transcript: ask only when
        there are files to delete.
        """
        path = f"%transcripts%{session_id}%"  # "/", "\\" or a JSON-escaped "\\"
        async with self.conn.execute(
            """
            SELECT EXISTS (SELECT 1 FROM sessions
                           WHERE session_id = ? OR parent_session_key = ? OR spawned_by = ?)
                OR EXISTS (SELECT 1 FROM transcript_entries
                           WHERE content LIKE ? OR tool_calls LIKE ? OR provider_messages LIKE ?)
                OR EXISTS (SELECT 1 FROM compacted_transcript_entries
                           WHERE content LIKE ? OR tool_calls LIKE ? OR provider_messages LIKE ?)
                OR EXISTS (SELECT 1 FROM session_summaries
                           WHERE summary_text LIKE ? OR summary_payload LIKE ?)
                OR EXISTS (SELECT 1 FROM session_context_states WHERE payload LIKE ?)
            """,
            (session_id, session_key, session_key, *[path] * 9),
        ) as cur:
            row = await cur.fetchone()
        return row is None or bool(row[0])

    @_serialized_write
    async def _delete_session_rows(self, session_key: str) -> SessionNode | None:
        """Delete the rows; the session they belonged to, ``None`` when there was none."""
        session_key = canonicalize_session_key(session_key)
        session = await self.get_session(session_key)
        if session is None:
            # No session row, but a spawn group's wake may still target the
            # key: a later session reusing it must not be woken for it.
            await self.conn.execute(
                "DELETE FROM subagent_wakes WHERE parent_session_key = ?", (session_key,)
            )
            await self.conn.execute(_DELETE_TURN_DELIVERIES_OF_SESSION, (session_key, session_key))
            await self.conn.execute(
                "DELETE FROM session_goals WHERE session_key = ?", (session_key,)
            )
            await self.conn.execute(
                "DELETE FROM session_diff_notes WHERE session_key = ?", (session_key,)
            )
            await self.conn.commit()
            return None
        # Session keys are deterministic, so any row left behind here resurfaces
        # in the next session that reuses the key. Delete every session-scoped
        # table in one transaction: no table declares a foreign key, so a partial
        # failure would otherwise orphan children under a deleted session.
        # A reset gives the session a new id and may leave the rows of the old one
        # (``rotate_session_id_archive_only``): those are found by the key.
        await self.conn.execute("BEGIN IMMEDIATE")
        try:
            await self.conn.execute(
                "DELETE FROM transcript_entries WHERE session_id = ? OR session_key = ?",
                (session.session_id, session_key),
            )
            await self.conn.execute(
                "DELETE FROM compacted_transcript_entries WHERE session_id = ? OR session_key = ?",
                (session.session_id, session_key),
            )
            await self.conn.execute(
                "DELETE FROM session_summaries WHERE session_id = ? OR session_key = ?",
                (session.session_id, session_key),
            )
            await self.conn.execute(
                "DELETE FROM session_context_states WHERE session_id = ? OR session_key = ?",
                (session.session_id, session_key),
            )
            await self.conn.execute(
                "DELETE FROM agent_tasks WHERE session_key = ?",
                (session_key,),
            )
            await self.conn.execute(
                "DELETE FROM memory_durable_receipts WHERE session_key = ?",
                (session_key,),
            )
            await self.conn.execute(
                "DELETE FROM subagent_wakes WHERE parent_session_key = ?",
                (session_key,),
            )
            await self.conn.execute(_DELETE_TURN_DELIVERIES_OF_SESSION, (session_key, session_key))
            await self.conn.execute(
                "DELETE FROM session_goals WHERE session_key = ?", (session_key,)
            )
            await self.conn.execute(
                "DELETE FROM session_diff_notes WHERE session_key = ?", (session_key,)
            )
            await self.conn.execute("DELETE FROM sessions WHERE session_key = ?", (session_key,))
            await self.conn.commit()
        except Exception:
            await self.conn.rollback()
            raise
        return session

    async def list_stale_session_keys(self, before_ms: int) -> list[str]:
        """Return keys of sessions not updated since ``before_ms`` epoch ms.

        Split out of :meth:`prune_stale_sessions` so callers that need to drop
        per-session state outside storage (in-memory runtime bookkeeping, live
        tasks) can see the keys before the rows are gone.
        """
        async with self.conn.execute(
            "SELECT session_key FROM sessions WHERE updated_at < ?",
            (before_ms,),
        ) as cur:
            rows = await cur.fetchall()
        return [row[0] for row in rows]

    async def prune_stale_sessions(self, before_ms: int) -> int:
        """Delete sessions not updated since before_ms epoch ms. Returns count deleted.

        Storage-only: it does not evict the process-global runtime state keyed
        by session. Prefer ``SessionManager.prune_stale``, which does.
        """
        session_keys = await self.list_stale_session_keys(before_ms)
        for session_key in session_keys:
            await self.delete_session(session_key)
        return len(session_keys)

    async def count_sessions(self, agent_id: str | None = None) -> int:
        """Session rows, or just *agent_id*'s when given."""
        sql = "SELECT COUNT(*) FROM sessions"
        params: list[Any] = []
        if agent_id is not None:
            sql += " WHERE agent_id = ?"
            params.append(normalize_agent_id(agent_id))
        async with self.conn.execute(sql, params) as cur:
            row = await cur.fetchone()
        return row[0] if row else 0

    @_serialized_write
    async def increment_epoch(self, session_key: str) -> int:
        """Atomically increment the epoch counter for a session.

        Returns the new epoch value. Raises KeyError if the session is not found.
        """
        session_key = canonicalize_session_key(session_key)
        await self.conn.execute(
            "UPDATE sessions SET epoch = epoch + 1 WHERE session_key = ?",
            (session_key,),
        )
        await self.conn.commit()
        async with self.conn.execute(
            "SELECT epoch FROM sessions WHERE session_key = ?", (session_key,)
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            raise KeyError(f"Session not found: {session_key}")
        return int(row[0])

    async def get_epoch(self, session_key: str) -> int:
        """Return current epoch for a session (0 if not found)."""
        session_key = canonicalize_session_key(session_key)
        async with self.conn.execute(
            "SELECT epoch FROM sessions WHERE session_key = ?", (session_key,)
        ) as cur:
            row = await cur.fetchone()
        return int(row[0]) if row is not None else 0

    # ── AgentTask ledger CRUD ───────────────────────────────────────────────

    @_serialized_write
    async def create_agent_task(self, task: AgentTaskRecord) -> AgentTaskRecord:
        task.session_key = canonicalize_session_key(task.session_key)
        task.agent_id = normalize_agent_id(task.agent_id)
        data = task.model_dump()
        cols = list(data.keys())
        placeholders = ", ".join("?" for _ in cols)
        values = [_serialize(data[c]) for c in cols]
        sql = f"INSERT INTO agent_tasks ({', '.join(cols)}) VALUES ({placeholders})"
        await self.conn.execute(sql, values)
        await self.conn.commit()
        return task

    async def get_agent_task(self, task_id: str) -> AgentTaskRecord | None:
        async with self.conn.execute(
            "SELECT * FROM agent_tasks WHERE task_id = ?",
            (task_id,),
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            return None
        return AgentTaskRecord(**_deserialize_row(dict(row)))

    @_serialized_write
    async def update_agent_task(self, task_id: str, **fields: Any) -> AgentTaskRecord:
        if not fields:
            existing = await self.get_agent_task(task_id)
            if existing is None:
                raise KeyError(f"Agent task not found: {task_id}")
            return existing

        allowed = set(AgentTaskRecord.model_fields) - {"task_id", "created_at"}
        unknown = sorted(set(fields) - allowed)
        if unknown:
            raise ValueError(f"Unknown agent task fields: {', '.join(unknown)}")
        fields.setdefault("updated_at", _now_ms())
        assignments = ", ".join(f"{name} = ?" for name in fields)
        values = [_serialize(value) for value in fields.values()]
        values.append(task_id)
        await self.conn.execute(
            f"UPDATE agent_tasks SET {assignments} WHERE task_id = ?",
            values,
        )
        await self.conn.commit()
        updated = await self.get_agent_task(task_id)
        if updated is None:
            raise KeyError(f"Agent task not found: {task_id}")
        return updated

    async def list_agent_tasks(
        self,
        session_key: str | None = None,
        status: str | AgentTaskStatus | None = None,
        limit: int = 100,
        offset: int = 0,
        newest_first: bool = False,
    ) -> list[AgentTaskRecord]:
        """List agent tasks, oldest first.

        ``newest_first`` selects the newest ``limit`` rows instead of the
        oldest ones -- what a caller watching a live session needs once a
        session has more lifetime tasks than the limit. The rows are still
        returned oldest-first so ``rows[-1]`` stays the latest task.
        ``list_agent_tasks_for_sessions`` already windows this way.
        """
        clauses: list[str] = []
        params: list[Any] = []
        if session_key is not None:
            clauses.append("session_key = ?")
            params.append(canonicalize_session_key(session_key))
        if status is not None:
            clauses.append("status = ?")
            params.append(str(status))
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params += [limit, offset]
        order = "DESC" if newest_first else "ASC"
        sql = (
            f"SELECT * FROM agent_tasks {where} "
            f"ORDER BY created_at {order}, rowid {order} LIMIT ? OFFSET ?"
        )
        async with self.conn.execute(sql, params) as cur:
            rows = await cur.fetchall()
        if newest_first:
            # Reverse in Python rather than re-sorting in SQL: `SELECT *` does
            # not carry `rowid`, so an outer ORDER BY would have to tie-break
            # on another column and could reorder rows sharing a `created_at`.
            rows = list(reversed(rows))
        return [AgentTaskRecord(**_deserialize_row(dict(row))) for row in rows]

    async def list_finished_agent_tasks(
        self,
        *,
        limit: int,
        exclude_run_kinds: Iterable[str] = (),
        only_run_kinds: Iterable[str] | None = None,
    ) -> list[AgentTaskRecord]:
        """The *limit* tasks that ended last, the latest first.

        One read per terminal status, each walking ``idx_agent_tasks_status_updated``
        backwards (the terminal write stamps ``updated_at``) and stopping at
        *limit* rows, so the cost follows *limit*, not the size of the ledger.
        Rows of *exclude_run_kinds* are skipped by the read; with
        *only_run_kinds*, only rows of those run kinds are read. The reads are
        merged by ``finished_at``.
        """
        if limit <= 0:
            return []
        clause = ""
        filter_args: list[str] = []
        if only_run_kinds is not None:
            only = sorted(set(only_run_kinds))
            if not only:
                return []
            clause = f" AND run_kind IN ({', '.join('?' for _ in only)})"
            filter_args = only
        else:
            excluded = sorted(set(exclude_run_kinds))
            if excluded:
                clause = f" AND run_kind NOT IN ({', '.join('?' for _ in excluded)})"
                filter_args = excluded
        found: list[AgentTaskRecord] = []
        for status in _TERMINAL_AGENT_TASK_STATUSES:
            sql = (
                f"SELECT * FROM agent_tasks WHERE status = ?{clause} "
                "ORDER BY updated_at DESC LIMIT ?"
            )
            async with self.conn.execute(sql, [status, *filter_args, limit]) as cur:
                rows = await cur.fetchall()
            found.extend(AgentTaskRecord(**_deserialize_row(dict(row))) for row in rows)
        found.sort(key=lambda r: r.finished_at or r.updated_at or 0, reverse=True)
        return found[:limit]

    async def get_sessions_by_keys(self, session_keys: Iterable[str]) -> dict[str, SessionNode]:
        """The rows of *session_keys* that exist, by canonical key, in one read per 900 keys."""
        keys = list(dict.fromkeys(canonicalize_session_key(key) for key in session_keys))
        found: dict[str, SessionNode] = {}
        for index in range(0, len(keys), _SQLITE_VARIABLE_CHUNK_SIZE):
            chunk = keys[index : index + _SQLITE_VARIABLE_CHUNK_SIZE]
            placeholders = ", ".join("?" for _ in chunk)
            async with self.conn.execute(
                f"SELECT * FROM sessions WHERE session_key IN ({placeholders})", chunk
            ) as cur:
                rows = await cur.fetchall()
            for row in rows:
                node = SessionNode(**_deserialize_row(dict(row)))
                found[node.session_key] = node
        return found

    async def latest_agent_task(
        self, session_key: str, *, run_kinds: Iterable[str]
    ) -> AgentTaskRecord | None:
        """The newest task of *session_key* with one of *run_kinds*, if any.

        Filtered in SQL, so it is found however many tasks of other kinds the
        session ran since.
        """
        kinds = sorted({str(kind) for kind in run_kinds})
        if not kinds:
            return None
        placeholders = ", ".join("?" for _ in kinds)
        sql = (
            f"SELECT * FROM agent_tasks WHERE session_key = ? AND run_kind IN ({placeholders}) "
            "ORDER BY created_at DESC, rowid DESC LIMIT 1"
        )
        async with self.conn.execute(sql, [canonicalize_session_key(session_key), *kinds]) as cur:
            row = await cur.fetchone()
        return AgentTaskRecord(**_deserialize_row(dict(row))) if row is not None else None

    async def _child_reports(self, session_key: str) -> list[tuple[str, dict[str, Any]]]:
        """``(task_id, details)`` of *session_key*'s runs reported to its parent."""
        async with self.conn.execute(
            "SELECT task_id, details FROM agent_tasks WHERE session_key = ? AND details LIKE ?",
            (session_key, f'%"{CHILD_REPORT_KEY}"%'),
        ) as cur:
            rows = await cur.fetchall()
        found: list[tuple[str, dict[str, Any]]] = []
        for task_id, raw in rows:
            try:
                details = json.loads(raw) if isinstance(raw, str) else raw
            except (json.JSONDecodeError, TypeError):
                continue
            if isinstance(details, dict) and isinstance(details.get(CHILD_REPORT_KEY), dict):
                found.append((str(task_id), details))
        return found

    async def get_child_report(self, session_key: str) -> dict[str, Any] | None:
        """The report of *session_key* to its parent, when one was recorded.

        What :meth:`record_child_report` wrote, plus the reported ``task_id``.
        """
        reports = await self._child_reports(canonicalize_session_key(session_key))
        if not reports:
            return None
        task_id, details = reports[0]
        return {**details[CHILD_REPORT_KEY], "task_id": task_id}

    async def has_child_completion(self, parent_session_key: str, child_session_key: str) -> bool:
        """Whether *parent_session_key*'s transcript holds a completion of the child.

        The line a child's report leaves on its parent's transcript, live or
        archived by a compaction. It is how a report made by a gateway from
        before :meth:`record_child_report` can still be told.
        """
        params = (
            canonicalize_session_key(parent_session_key),
            canonicalize_session_key(child_session_key),
        )
        for table in ("transcript_entries", "compacted_transcript_entries"):
            sql = (
                f"SELECT 1 FROM {table} WHERE session_key = ? "
                "AND provenance_source_tool = 'subagent_completion' "
                "AND provenance_source_session_key = ? LIMIT 1"
            )
            async with self.conn.execute(sql, params) as cur:
                if await cur.fetchone() is not None:
                    return True
        return False

    @_serialized_write
    async def record_child_report(
        self,
        *,
        session_key: str,
        task_id: str,
        report: dict[str, Any],
        once_per_session: bool,
        session_status: str | None = None,
    ) -> bool:
        """Record that the run *task_id* is being reported to its parent, once.

        ``False`` when it was reported before: this very run, or with
        *once_per_session* any run of the session (a subagent's session is
        one spawned run, however many turns it took). The mark lives in the
        run's ledger row (``details``), so it holds across restarts. A run
        without a ledger row has nothing to be marked on and is never refused.

        With *session_status* the session's end is written in the same
        transaction as the mark: a crash right after it cannot leave a
        session that is reported and still ``running``.
        """
        session_key = canonicalize_session_key(session_key)
        reported = await self._child_reports(session_key)
        if any(once_per_session or reported_id == task_id for reported_id, _ in reported):
            return False
        async with self.conn.execute(
            "SELECT details FROM agent_tasks WHERE task_id = ?", (task_id,)
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            return True
        try:
            details = json.loads(row[0]) if isinstance(row[0], str) else row[0]
        except (json.JSONDecodeError, TypeError):
            details = None
        details = dict(details) if isinstance(details, dict) else {}
        details[CHILD_REPORT_KEY] = report
        await self.conn.execute(
            "UPDATE agent_tasks SET details = ? WHERE task_id = ?",
            (_serialize(details), task_id),
        )
        if session_status is not None:
            now = _now_ms()
            await self.conn.execute(
                "UPDATE sessions SET status = ?, ended_at = ?, updated_at = ? "
                "WHERE session_key = ?",
                (str(session_status), now, now, session_key),
            )
        await self.conn.commit()
        return True

    @_serialized_write
    async def upsert_memory_durable_receipt(
        self,
        receipt: MemoryDurableReceipt,
    ) -> MemoryDurableReceipt:
        receipt.session_key = canonicalize_session_key(receipt.session_key)
        receipt.updated_at = _now_ms()
        data = receipt.model_dump()
        cols = list(data.keys())
        placeholders = ", ".join("?" for _ in cols)
        updates = ", ".join(
            f"{col}=excluded.{col}"
            for col in cols
            if col not in {"receipt_id", "idempotency_key", "created_at"}
        )
        values = [_serialize(data[col]) for col in cols]
        await self.conn.execute(
            f"""
            INSERT INTO memory_durable_receipts ({", ".join(cols)})
            VALUES ({placeholders})
            ON CONFLICT(idempotency_key) DO UPDATE SET {updates}
            """,
            values,
        )
        await self.conn.commit()
        rows = await self.list_memory_durable_receipts(
            session_key=receipt.session_key,
            idempotency_key=receipt.idempotency_key,
            limit=1,
        )
        return rows[0]

    async def list_memory_durable_receipts(
        self,
        session_key: str | None = None,
        session_id: str | None = None,
        scope: str | None = None,
        status: str | None = None,
        coverage_turn_id: str | None = None,
        coverage_hash: str | None = None,
        coverage_entry_count: int | None = None,
        idempotency_key: str | None = None,
        limit: int = 100,
    ) -> list[MemoryDurableReceipt]:
        clauses: list[str] = []
        params: list[Any] = []
        if session_key is not None:
            clauses.append("session_key = ?")
            params.append(canonicalize_session_key(session_key))
        if session_id is not None:
            clauses.append("session_id = ?")
            params.append(session_id)
        if scope is not None:
            clauses.append("scope = ?")
            params.append(scope)
        if status is not None:
            clauses.append("status = ?")
            params.append(status)
        if coverage_turn_id is not None:
            clauses.append("coverage_turn_id = ?")
            params.append(coverage_turn_id)
        if coverage_hash is not None:
            clauses.append("coverage_hash = ?")
            params.append(coverage_hash)
        if coverage_entry_count is not None:
            clauses.append("coverage_entry_count = ?")
            params.append(coverage_entry_count)
        if idempotency_key is not None:
            clauses.append("idempotency_key = ?")
            params.append(idempotency_key)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)
        async with self.conn.execute(
            f"""
            SELECT * FROM memory_durable_receipts
            {where}
            ORDER BY created_at ASC, rowid ASC
            LIMIT ?
            """,
            params,
        ) as cur:
            rows = await cur.fetchall()
        return [MemoryDurableReceipt(**_deserialize_row(dict(row))) for row in rows]

    @_serialized_write
    async def update_memory_durable_receipt(
        self,
        receipt_id: str,
        **fields: Any,
    ) -> MemoryDurableReceipt:
        allowed = set(MemoryDurableReceipt.model_fields) - {"receipt_id", "created_at"}
        unknown = sorted(set(fields) - allowed)
        if unknown:
            raise ValueError(f"Unknown memory durable receipt fields: {', '.join(unknown)}")
        if "session_key" in fields:
            fields["session_key"] = canonicalize_session_key(fields["session_key"])
        fields.setdefault("updated_at", _now_ms())
        assignments = ", ".join(f"{name} = ?" for name in fields)
        values = [_serialize(value) for value in fields.values()]
        values.append(receipt_id)
        await self.conn.execute(
            f"UPDATE memory_durable_receipts SET {assignments} WHERE receipt_id = ?",
            values,
        )
        await self.conn.commit()
        async with self.conn.execute(
            "SELECT * FROM memory_durable_receipts WHERE receipt_id = ?",
            (receipt_id,),
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            raise KeyError(f"Memory durable receipt not found: {receipt_id}")
        return MemoryDurableReceipt(**_deserialize_row(dict(row)))

    async def list_agent_tasks_for_sessions(
        self,
        session_keys: list[str],
        limit_per_session: int = 100,
    ) -> dict[str, list[AgentTaskRecord]]:
        keys = list(dict.fromkeys(canonicalize_session_key(key) for key in session_keys))
        grouped: dict[str, list[AgentTaskRecord]] = {key: [] for key in keys}
        if not keys or limit_per_session <= 0:
            return grouped

        for index in range(0, len(keys), _SQLITE_VARIABLE_CHUNK_SIZE):
            chunk = keys[index : index + _SQLITE_VARIABLE_CHUNK_SIZE]
            placeholders = ", ".join("?" for _ in chunk)
            sql = (
                f"SELECT * FROM agent_tasks WHERE session_key IN ({placeholders}) "
                "ORDER BY session_key ASC, created_at DESC, rowid DESC"
            )
            async with self.conn.execute(sql, chunk) as cur:
                rows = await cur.fetchall()

            for row in rows:
                task = AgentTaskRecord(**_deserialize_row(dict(row)))
                bucket = grouped.setdefault(task.session_key, [])
                if len(bucket) < limit_per_session:
                    bucket.append(task)
        return grouped

    async def first_agent_task_starts(self, session_keys: list[str]) -> dict[str, int]:
        """Earliest ``started_at`` per session over all its task rows (started ones only)."""
        keys = list(dict.fromkeys(canonicalize_session_key(key) for key in session_keys))
        found: dict[str, int] = {}
        for index in range(0, len(keys), _SQLITE_VARIABLE_CHUNK_SIZE):
            chunk = keys[index : index + _SQLITE_VARIABLE_CHUNK_SIZE]
            placeholders = ", ".join("?" for _ in chunk)
            sql = (
                f"SELECT session_key, MIN(started_at) FROM agent_tasks "
                f"WHERE session_key IN ({placeholders}) AND started_at IS NOT NULL "
                "GROUP BY session_key"
            )
            async with self.conn.execute(sql, chunk) as cur:
                for row in await cur.fetchall():
                    found[str(row[0])] = int(row[1])
        return found

    @_serialized_write
    async def mark_abandoned_agent_tasks(self, now_ms: int | None = None) -> int:
        """Mark non-terminal persisted tasks as abandoned after process restart."""
        ts = now_ms or _now_ms()
        cur = await self.conn.execute(
            """
            UPDATE agent_tasks
            SET status = ?,
                updated_at = ?,
                finished_at = COALESCE(finished_at, ?),
                terminal_reason = COALESCE(terminal_reason, ?)
            WHERE status IN (?, ?)
            """,
            (
                AgentTaskStatus.ABANDONED,
                ts,
                ts,
                "process_restart",
                AgentTaskStatus.QUEUED,
                AgentTaskStatus.RUNNING,
            ),
        )
        await self.conn.commit()
        return int(cur.rowcount if cur.rowcount is not None else 0)

    # ── Session goals ────────────────────────────────────────────────────────

    async def get_session_goal(self, session_key: str) -> dict[str, Any] | None:
        async with self.conn.execute(
            "SELECT goal FROM session_goals WHERE session_key = ?",
            (canonicalize_session_key(session_key),),
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            return None
        try:
            value = json.loads(row[0])
        except (TypeError, ValueError):
            return None
        return value if isinstance(value, dict) else None

    @_serialized_write
    async def put_session_goal(self, session_key: str, goal: dict[str, Any]) -> None:
        await self.conn.execute(
            """
            INSERT INTO session_goals (session_key, goal, updated_at) VALUES (?, ?, ?)
            ON CONFLICT(session_key) DO UPDATE SET
                goal = excluded.goal, updated_at = excluded.updated_at
            """,
            (
                canonicalize_session_key(session_key),
                json.dumps(goal, ensure_ascii=False),
                int(time.time() * 1000),
            ),
        )
        await self.conn.commit()

    @_serialized_write
    async def delete_session_goal(self, session_key: str) -> None:
        await self.conn.execute(
            "DELETE FROM session_goals WHERE session_key = ?",
            (canonicalize_session_key(session_key),),
        )
        await self.conn.commit()

    @_serialized_write
    async def pause_active_session_goals(self, reason: str) -> list[str]:
        """Pause every goal still ``active`` (boot: a restart must not auto-continue)."""
        async with self.conn.execute("SELECT session_key, goal FROM session_goals") as cur:
            rows = await cur.fetchall()
        paused: list[str] = []
        for key, raw in rows:
            try:
                goal = json.loads(raw)
            except (TypeError, ValueError):
                continue
            if not isinstance(goal, dict) or goal.get("status") != "active":
                continue
            goal.update(status="paused", stop_reason=reason)
            await self.conn.execute(
                "UPDATE session_goals SET goal = ? WHERE session_key = ?",
                (json.dumps(goal, ensure_ascii=False), key),
            )
            paused.append(key)
        await self.conn.commit()
        return paused

    # ── Turn delivery outbox ─────────────────────────────────────────────────

    @_serialized_write
    async def put_turn_delivery(
        self,
        *,
        delivery_id: str,
        kind: str,
        source_session_key: str,
        source_task_id: str | None,
        dest_session_key: str,
        dest_session_id: str | None,
        dest_task_id: str | None,
        state: str,
        payload: dict[str, Any],
        now_ms: int,
        next_attempt_at: int | None = None,
        reason: str | None = None,
        lease_owner: str | None = None,
        staged_at: int | None = None,
    ) -> tuple[bool, dict[str, Any]]:
        """Insert a delivery row unless *delivery_id* exists; return ``(created, row)``.

        The id is the delivery's idempotency key: a second ``put`` with the
        same id changes nothing and hands back the row as it stands.
        """

        cur = await self.conn.execute(
            """
            INSERT OR IGNORE INTO turn_deliveries (
                delivery_id, kind, source_session_key, source_task_id,
                dest_session_key, dest_session_id, dest_task_id, state, payload,
                attempts, next_attempt_at, reason, last_error, lease_owner, staged_at,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, NULL, ?, ?, ?, ?)
            """,
            (
                delivery_id,
                kind,
                canonicalize_session_key(source_session_key),
                source_task_id,
                canonicalize_session_key(dest_session_key),
                dest_session_id,
                dest_task_id,
                state,
                json.dumps(payload, ensure_ascii=False),
                now_ms if next_attempt_at is None else next_attempt_at,
                reason,
                lease_owner,
                staged_at,
                now_ms,
                now_ms,
            ),
        )
        created = bool(cur.rowcount)
        await self.conn.commit()
        row = await self.get_turn_delivery(delivery_id)
        assert row is not None
        return created, row

    async def get_turn_delivery(self, delivery_id: str) -> dict[str, Any] | None:
        async with self.conn.execute(
            f"SELECT {', '.join(_TURN_DELIVERY_COLUMNS)} FROM turn_deliveries "
            "WHERE delivery_id = ?",
            (delivery_id,),
        ) as cur:
            row = await cur.fetchone()
        return _turn_delivery_row(row) if row is not None else None

    @_serialized_write
    async def update_turn_delivery(
        self,
        delivery_id: str,
        *,
        kind: str | None = None,
        expected_state: str | tuple[str, ...] | None = None,
        expected_next_attempt_at: int | None = None,
        expected_reason: str | None = None,
        **fields: Any,
    ) -> bool:
        """Set *fields* on a delivery row; ``True`` when a row was changed.

        The change is one conditional ``UPDATE``: only a row of *kind*, still
        in *expected_state* (one state, or any of several), with
        *expected_next_attempt_at* unchanged and still carrying
        *expected_reason*, is written. Of two writers racing for one
        transition, or for one attempt at sending, exactly one sees ``True``.
        """

        unknown = set(fields) - _TURN_DELIVERY_UPDATABLE
        if unknown:
            raise ValueError(f"unknown turn_deliveries fields: {sorted(unknown)}")
        if not fields:
            return False
        if "payload" in fields:
            fields["payload"] = json.dumps(fields["payload"], ensure_ascii=False)
        assignments = ", ".join(f"{name} = ?" for name in fields)
        where = "delivery_id = ?"
        params: list[Any] = [*fields.values(), delivery_id]
        if kind is not None:
            where += " AND kind = ?"
            params.append(kind)
        if isinstance(expected_state, str):
            where += " AND state = ?"
            params.append(expected_state)
        elif expected_state is not None:
            where += f" AND state IN ({', '.join('?' for _ in expected_state)})"
            params.extend(expected_state)
        if expected_next_attempt_at is not None:
            where += " AND next_attempt_at = ?"
            params.append(expected_next_attempt_at)
        if expected_reason is not None:
            where += " AND reason = ?"
            params.append(expected_reason)
        cur = await self.conn.execute(
            f"UPDATE turn_deliveries SET {assignments} WHERE {where}", params
        )
        await self.conn.commit()
        return bool(cur.rowcount)

    @_serialized_write
    async def release_turn_delivery_leases(self, kind: str, owner: str, now_ms: int) -> int:
        """Make pending rows of *kind* held by another process due now.

        A process that died while sending left its rows held until the hold
        lapses; the one that replaced it takes them back at once. Rows *owner*
        itself holds are left alone.
        """

        cur = await self.conn.execute(
            "UPDATE turn_deliveries SET next_attempt_at = ?, lease_owner = NULL, updated_at = ? "
            "WHERE kind = ? AND state = 'pending' AND lease_owner IS NOT NULL "
            "AND lease_owner != ?",
            (now_ms, now_ms, kind, owner),
        )
        await self.conn.commit()
        return int(cur.rowcount if cur.rowcount is not None else 0)

    async def list_due_turn_deliveries(
        self,
        kind: str,
        now_ms: int,
        limit: int = 50,
        *,
        ordered_attempts: int = 3,
        order_hold_ms: int = 60_000,
    ) -> list[dict[str, Any]]:
        """Pending rows of *kind* whose next attempt is due, oldest first.

        A destination takes its rows in the order they were recorded: a row is
        not due while an older pending row for the same destination is still
        waiting (held by a sender, or backing off after a failure). Only for
        so long, or one bad row would starve its destination: the older row
        stops counting once it failed *ordered_attempts* times, or once a
        sender has held it for *order_hold_ms* without an outcome.
        """

        columns = ", ".join(f"d.{column}" for column in _TURN_DELIVERY_COLUMNS)
        async with self.conn.execute(
            f"SELECT {columns} FROM turn_deliveries AS d "
            "WHERE d.kind = ? AND d.state = 'pending' AND d.next_attempt_at <= ? "
            "AND NOT EXISTS ("
            "SELECT 1 FROM turn_deliveries AS older "
            "WHERE older.kind = d.kind AND older.dest_session_key = d.dest_session_key "
            "AND older.state = 'pending' "
            "AND older.attempts < ? "
            "AND NOT (older.lease_owner IS NOT NULL AND older.updated_at <= ?) "
            "AND (older.created_at < d.created_at "
            "OR (older.created_at = d.created_at AND older.rowid < d.rowid))) "
            "ORDER BY d.created_at ASC, d.rowid ASC LIMIT ?",
            (kind, now_ms, ordered_attempts, now_ms - order_hold_ms, limit),
        ) as cur:
            rows = await cur.fetchall()
        return [_turn_delivery_row(row) for row in rows]

    async def list_turn_deliveries(
        self,
        kind: str,
        state: str,
        limit: int = 200,
        *,
        source_task_id: str | None = None,
        dest_session_key: str | None = None,
        reason: str | None = None,
    ) -> list[dict[str, Any]]:
        """Rows of *kind* in *state*, oldest first.

        Optionally of one source run, of one destination, or carrying one
        *reason*.
        """

        where = "kind = ? AND state = ?"
        params: list[Any] = [kind, state]
        if reason is not None:
            where += " AND reason = ?"
            params.append(reason)
        if source_task_id is not None:
            where += " AND source_task_id = ?"
            params.append(source_task_id)
        if dest_session_key is not None:
            where += " AND dest_session_key = ?"
            params.append(canonicalize_session_key(dest_session_key))
        params.append(limit)
        async with self.conn.execute(
            f"SELECT {', '.join(_TURN_DELIVERY_COLUMNS)} FROM turn_deliveries "
            f"WHERE {where} ORDER BY created_at ASC, rowid ASC LIMIT ?",
            params,
        ) as cur:
            rows = await cur.fetchall()
        return [_turn_delivery_row(row) for row in rows]

    @_serialized_write
    async def count_peer_message(self, conversation_id: str, *, limit: int, now_ms: int) -> bool:
        """Count one more message of the exchange *conversation_id*, up to *limit*.

        ``False`` when the exchange already holds *limit* messages: nothing is
        counted. One statement, so two sends racing for the last place cannot
        both take it.
        """

        if limit < 1:
            return False
        cur = await self.conn.execute(
            "INSERT INTO peer_conversations (conversation_id, messages, created_at, updated_at) "
            "VALUES (?, 1, ?, ?) "
            "ON CONFLICT(conversation_id) DO UPDATE SET "
            "messages = messages + 1, updated_at = excluded.updated_at "
            "WHERE peer_conversations.messages < ?",
            (conversation_id, now_ms, now_ms, limit),
        )
        await self.conn.commit()
        return bool(cur.rowcount)

    async def peer_message_count(self, conversation_id: str) -> int:
        async with self.conn.execute(
            "SELECT messages FROM peer_conversations WHERE conversation_id = ?",
            (conversation_id,),
        ) as cur:
            row = await cur.fetchone()
        return int(row[0]) if row else 0

    @_serialized_write
    async def prune_peer_conversations(self, before_ms: int) -> int:
        """Delete the counts of exchanges untouched since *before_ms*."""

        cur = await self.conn.execute(
            "DELETE FROM peer_conversations WHERE updated_at < ?", (before_ms,)
        )
        await self.conn.commit()
        return int(cur.rowcount if cur.rowcount is not None else 0)

    @_serialized_write
    async def prune_turn_deliveries(self, kind: str, before_ms: int) -> int:
        """Delete rows of *kind* that are done with and untouched since *before_ms*.

        ``pending`` rows are the worker's: it drops them after its own age limit.
        """

        cur = await self.conn.execute(
            "DELETE FROM turn_deliveries WHERE kind = ? "
            "AND state IN ('delivered', 'dropped', 'claimed', 'awaiting') AND updated_at < ?",
            (kind, before_ms),
        )
        await self.conn.commit()
        return int(cur.rowcount if cur.rowcount is not None else 0)

    async def list_interrupted_agent_tasks(
        self,
        terminal_reasons: list[str],
        *,
        since_ms: int,
        limit: int = 500,
    ) -> list[AgentTaskRecord]:
        """Abandoned tasks with one of *terminal_reasons*, created since *since_ms*.

        What restart recovery starts from: the tasks the startup sweep above
        just abandoned (``process_restart``) and the ones a shutdown stopped.
        Newest first.
        """
        if not terminal_reasons or limit <= 0:
            return []
        placeholders = ", ".join("?" for _ in terminal_reasons)
        sql = (
            "SELECT * FROM agent_tasks WHERE status = ? "
            f"AND terminal_reason IN ({placeholders}) AND created_at >= ? "
            "ORDER BY created_at DESC, rowid DESC LIMIT ?"
        )
        params: list[Any] = [AgentTaskStatus.ABANDONED, *terminal_reasons, since_ms, limit]
        async with self.conn.execute(sql, params) as cur:
            rows = await cur.fetchall()
        return [AgentTaskRecord(**_deserialize_row(dict(row))) for row in rows]

    # ── Setup proposals ──────────────────────────────────────────────────────

    @_serialized_write
    async def insert_setup_proposal(self, record: dict[str, Any]) -> None:
        """Store a new proposal. *record* is keyed by ``_SETUP_PROPOSAL_COLUMNS``."""

        values = [_setup_proposal_value(name, record.get(name)) for name in _SETUP_PROPOSAL_COLUMNS]
        await self.conn.execute(
            f"INSERT INTO setup_proposals ({', '.join(_SETUP_PROPOSAL_COLUMNS)}) "
            f"VALUES ({', '.join('?' for _ in _SETUP_PROPOSAL_COLUMNS)})",
            values,
        )
        await self.conn.commit()

    @_serialized_write
    async def insert_setup_proposal_if_room(
        self, record: dict[str, Any], *, agent_id: str, now_ms: int, limit: int
    ) -> bool:
        """Store a new proposal unless *agent_id* already has *limit* pending ones.

        The count and the insert are one statement, so two filings that race
        cannot both see room. Returns ``False`` when the agent is at the limit.
        """

        values = [_setup_proposal_value(name, record.get(name)) for name in _SETUP_PROPOSAL_COLUMNS]
        cursor = await self.conn.execute(
            f"INSERT INTO setup_proposals ({', '.join(_SETUP_PROPOSAL_COLUMNS)}) "
            f"SELECT {', '.join('?' for _ in _SETUP_PROPOSAL_COLUMNS)} "
            "WHERE (SELECT COUNT(*) FROM setup_proposals "
            "WHERE requester_agent_id = ? AND status = 'pending' AND expires_at > ?) < ?",
            [*values, agent_id, now_ms, limit],
        )
        inserted = bool(cursor.rowcount)
        await self.conn.commit()
        return inserted

    async def get_setup_proposal(self, proposal_id: str) -> dict[str, Any] | None:
        async with self.conn.execute(
            f"SELECT {', '.join(_SETUP_PROPOSAL_COLUMNS)} FROM setup_proposals WHERE id = ?",
            (proposal_id,),
        ) as cur:
            row = await cur.fetchone()
        return _setup_proposal_row(row) if row is not None else None

    async def list_setup_proposals(
        self, *, status: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        """Proposals, newest first, optionally only those in *status*."""

        where = "WHERE status = ? " if status is not None else ""
        params: list[Any] = [status] if status is not None else []
        params.append(limit)
        async with self.conn.execute(
            f"SELECT {', '.join(_SETUP_PROPOSAL_COLUMNS)} FROM setup_proposals {where}"
            "ORDER BY created_at DESC, id DESC LIMIT ?",
            params,
        ) as cur:
            rows = await cur.fetchall()
        return [_setup_proposal_row(row) for row in rows]

    async def count_pending_setup_proposals(self, agent_id: str, now_ms: int) -> int:
        """Proposals *agent_id* filed that are still pending and not yet expired."""

        async with self.conn.execute(
            "SELECT COUNT(*) FROM setup_proposals "
            "WHERE requester_agent_id = ? AND status = 'pending' AND expires_at > ?",
            (agent_id, now_ms),
        ) as cur:
            row = await cur.fetchone()
        return int(row[0]) if row is not None else 0

    @_serialized_write
    async def expire_setup_proposals(self, now_ms: int) -> list[str]:
        """Mark pending proposals whose TTL ran out as ``expired``; return their ids."""

        async with self.conn.execute(
            "SELECT id FROM setup_proposals WHERE status = 'pending' AND expires_at <= ?",
            (now_ms,),
        ) as cur:
            ids = [str(row[0]) for row in await cur.fetchall()]
        if ids:
            await self.conn.execute(
                "UPDATE setup_proposals SET status = 'expired', updated_at = ? "
                f"WHERE status = 'pending' AND id IN ({', '.join('?' for _ in ids)})",
                [now_ms, *ids],
            )
            await self.conn.commit()
        return ids

    @_serialized_write
    async def transition_setup_proposal(
        self,
        proposal_id: str,
        *,
        from_status: str,
        to_status: str,
        now_ms: int,
        fields: dict[str, Any] | None = None,
        expires_after: int | None = None,
    ) -> bool:
        """Move a proposal from *from_status* to *to_status* in one conditional write.

        Returns ``False`` when the row is not in *from_status* any more, so two
        decisions on one proposal cannot both win. With *expires_after* the
        move also needs the proposal's TTL to run past that time (``expires_at >
        expires_after``), so an approval cannot claim a proposal that expired
        while it was being checked.
        """

        assignments = ["status = ?", "updated_at = ?"]
        params: list[Any] = [to_status, now_ms]
        for name, value in (fields or {}).items():
            if name not in _SETUP_PROPOSAL_COLUMNS or name == "id":
                raise ValueError(f"unknown setup_proposals field: {name}")
            assignments.append(f"{name} = ?")
            params.append(_setup_proposal_value(name, value))
        where = "WHERE id = ? AND status = ?"
        params.extend([proposal_id, from_status])
        if expires_after is not None:
            where += " AND expires_at > ?"
            params.append(expires_after)
        cur = await self.conn.execute(
            f"UPDATE setup_proposals SET {', '.join(assignments)} {where}",
            params,
        )
        await self.conn.commit()
        return bool(cur.rowcount)

    async def find_setup_revert(self, original_id: str) -> dict[str, Any] | None:
        """The live revert of *original_id*: pending, approved or applied; ``None`` if none."""

        async with self.conn.execute(
            f"SELECT {', '.join(_SETUP_PROPOSAL_COLUMNS)} FROM setup_proposals "
            "WHERE revert_of = ? AND status IN ('pending', 'approved', 'applied') "
            "ORDER BY created_at DESC LIMIT 1",
            (original_id,),
        ) as cur:
            row = await cur.fetchone()
        return _setup_proposal_row(row) if row is not None else None

    @_serialized_write
    async def mark_setup_reverted(self, original_id: str, revert_id: str, now_ms: int) -> bool:
        """Record that *revert_id* undid *original_id*; ``False`` if it was already undone."""

        cur = await self.conn.execute(
            "UPDATE setup_proposals SET reverted_by = ?, updated_at = ? "
            "WHERE id = ? AND status = 'applied' AND reverted_by IS NULL",
            (revert_id, now_ms, original_id),
        )
        await self.conn.commit()
        return bool(cur.rowcount)

    # ── Operator proofs (remembered consoles) ────────────────────────────────

    @_serialized_write
    async def insert_operator_proof(self, record: dict[str, Any]) -> None:
        await self.conn.execute(
            f"INSERT INTO operator_proofs ({', '.join(_OPERATOR_PROOF_COLUMNS)}) "
            f"VALUES ({', '.join('?' for _ in _OPERATOR_PROOF_COLUMNS)})",
            [record[name] for name in _OPERATOR_PROOF_COLUMNS],
        )
        await self.conn.commit()

    async def list_operator_proofs(self) -> list[dict[str, Any]]:
        async with self.conn.execute(
            f"SELECT {', '.join(_OPERATOR_PROOF_COLUMNS)} FROM operator_proofs "
            "ORDER BY created_at, id"
        ) as cur:
            rows = await cur.fetchall()
        return [dict(zip(_OPERATOR_PROOF_COLUMNS, tuple(row), strict=True)) for row in rows]

    @_serialized_write
    async def touch_operator_proof(self, proof_id: str, last_used_at: int, expires_at: int) -> None:
        await self.conn.execute(
            "UPDATE operator_proofs SET last_used_at = ?, expires_at = ? WHERE id = ?",
            (last_used_at, expires_at, proof_id),
        )
        await self.conn.commit()

    @_serialized_write
    async def delete_operator_proof(self, proof_id: str) -> bool:
        cur = await self.conn.execute("DELETE FROM operator_proofs WHERE id = ?", (proof_id,))
        await self.conn.commit()
        return bool(cur.rowcount)

    @_serialized_write
    async def delete_operator_proofs(self, *, expired_before: int | None = None) -> int:
        """Delete every proof, or only those that expired before *expired_before*."""

        if expired_before is None:
            cur = await self.conn.execute("DELETE FROM operator_proofs")
        else:
            cur = await self.conn.execute(
                "DELETE FROM operator_proofs WHERE expires_at <= ?", (expired_before,)
            )
        await self.conn.commit()
        return int(cur.rowcount or 0)

    # ── "Needs you" inbox read state and diff notes ──────────────────────────

    async def list_activity_reads(self, item_ids: list[str]) -> set[str]:
        """Which of *item_ids* the operator marked read."""
        found: set[str] = set()
        for at in range(0, len(item_ids), 500):
            chunk = item_ids[at : at + 500]
            if not chunk:
                continue
            async with self.conn.execute(
                "SELECT item_id FROM activity_reads "
                f"WHERE item_id IN ({', '.join('?' for _ in chunk)})",
                chunk,
            ) as cur:
                found.update(str(row[0]) for row in await cur.fetchall())
        return found

    @_serialized_write
    async def mark_activity_read(
        self, item_ids: list[str], *, read_at: int, forget_before: int | None = None
    ) -> int:
        """Mark *item_ids* read; drop marks older than *forget_before* (ms) first."""
        if forget_before is not None:
            await self.conn.execute(
                "DELETE FROM activity_reads WHERE read_at < ?", (forget_before,)
            )
        marked = 0
        for item_id in item_ids:
            cur = await self.conn.execute(
                "INSERT OR IGNORE INTO activity_reads (item_id, read_at) VALUES (?, ?)",
                (item_id, read_at),
            )
            marked += int(cur.rowcount or 0)
        await self.conn.commit()
        return marked

    async def get_diff_notes(self, session_key: str) -> tuple[str, int] | None:
        """A session's diff notes as stored (JSON text) and when they were written."""
        async with self.conn.execute(
            "SELECT notes, updated_at FROM session_diff_notes WHERE session_key = ?",
            (canonicalize_session_key(session_key),),
        ) as cur:
            row = await cur.fetchone()
        return None if row is None else (str(row[0]), int(row[1]))

    @_serialized_write
    async def set_diff_notes(
        self,
        session_key: str,
        notes_json: str,
        updated_at: int,
        *,
        base_updated_at: int | None = None,
        max_sessions: int | None = None,
    ) -> Literal["ok", "conflict", "full"]:
        """Write a session's diff notes.

        With *base_updated_at*, only over that write (``0``: none yet), checked
        and written in one statement: a writer whose base is stale gets
        ``"conflict"`` and writes nothing. With *max_sessions*, notes for a
        session that has none are refused (``"full"``) once that many sessions
        hold notes.
        """
        key = canonicalize_session_key(session_key)
        if max_sessions is not None and notes_json != "[]":
            async with self.conn.execute(
                "SELECT COUNT(*) FROM session_diff_notes WHERE notes != '[]' AND session_key != ?",
                (key,),
            ) as cur:
                row = await cur.fetchone()
            if row is not None and int(row[0]) >= max_sessions:
                return "full"
        if base_updated_at is None:
            cur = await self.conn.execute(
                "INSERT INTO session_diff_notes (session_key, notes, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(session_key) DO UPDATE SET notes = excluded.notes, "
                "updated_at = excluded.updated_at",
                (key, notes_json, updated_at),
            )
        elif base_updated_at == 0:
            # No notes yet: a row another writer just made is a conflict.
            cur = await self.conn.execute(
                "INSERT INTO session_diff_notes (session_key, notes, updated_at) VALUES (?, ?, ?) "
                "ON CONFLICT(session_key) DO NOTHING",
                (key, notes_json, updated_at),
            )
        else:
            cur = await self.conn.execute(
                "UPDATE session_diff_notes SET notes = ?, updated_at = ? "
                "WHERE session_key = ? AND updated_at = ?",
                (notes_json, updated_at, key, base_updated_at),
            )
        written = bool(cur.rowcount)
        await self.conn.commit()
        return "ok" if written else "conflict"

    async def list_finished_spawned_sessions(
        self, *, ended_since_ms: int, limit: int = 100
    ) -> list[SessionNode]:
        """Spawned sessions that ended since *ended_since_ms*, the latest end first."""
        sql = (
            "SELECT * FROM sessions WHERE status != ? AND spawned_by IS NOT NULL "
            "AND spawned_by != '' AND ended_at IS NOT NULL AND ended_at >= ? "
            "ORDER BY ended_at DESC, session_key ASC LIMIT ?"
        )
        params = (str(SessionStatus.RUNNING), ended_since_ms, limit)
        async with self.conn.execute(sql, params) as cur:
            rows = await cur.fetchall()
        return [SessionNode(**_deserialize_row(dict(r))) for r in rows]

    # ── Activity timeline reads (``agentos.gateway.activity_timeline``) ──────
    #
    # Each read walks one existing index backwards from a position and stops
    # at *limit* rows, so its cost follows *limit*, not the size of the table.
    # A position is the last row a page showed: ``before`` excludes that row,
    # ``at`` includes it (a page that showed only some of a row's events).
    # Only the columns an event needs are read: never a message's text, a
    # tool's result text outside ``tool_calls`` or a task's error message.

    async def timeline_transcript_rows(
        self,
        session_key: str,
        *,
        limit: int,
        bound: int | None = None,
        inclusive: bool = False,
        archived: bool = False,
    ) -> list[dict[str, Any]]:
        """A session's transcript rows, the latest first, by ``idx_*_session_key``.

        *archived* reads the rows compaction moved out of the live transcript
        (``compacted_transcript_entries``). Rows come back as
        ``{"id", "message_id", "role", "created_at", "tool_calls"}``.
        """
        table = "compacted_transcript_entries" if archived else "transcript_entries"
        args: list[Any] = [canonicalize_session_key(session_key)]
        where = "session_key = ?"
        if bound is not None:
            where += " AND id <= ?" if inclusive else " AND id < ?"
            args.append(int(bound))
        sql = (
            f"SELECT id, message_id, role, created_at, tool_calls FROM {table} "
            f"WHERE {where} ORDER BY id DESC LIMIT ?"
        )
        async with self.conn.execute(sql, [*args, int(limit)]) as cur:
            rows = await cur.fetchall()
        return [_deserialize_row(dict(row)) for row in rows]

    async def timeline_session_tasks(
        self,
        session_key: str,
        *,
        limit: int,
        bound: int | None = None,
        inclusive: bool = False,
    ) -> list[dict[str, Any]]:
        """A session's task rows, the latest created first (by ``rowid``).

        One read per task status, each walking ``idx_agent_tasks_session_status``
        (whose entries end in the ``rowid``) and stopping at *limit*; merged by
        ``rowid``. A row keeps its ``rowid`` when its status changes, so a
        position stays put while a task runs and ends.
        """
        key = canonicalize_session_key(session_key)
        found: list[dict[str, Any]] = []
        for status in AgentTaskStatus:
            args: list[Any] = [key, status.value]
            where = "session_key = ? AND status = ?"
            if bound is not None:
                where += " AND rowid <= ?" if inclusive else " AND rowid < ?"
                args.append(int(bound))
            sql = (
                f"SELECT {_TIMELINE_TASK_COLUMNS} FROM agent_tasks "
                f"WHERE {where} ORDER BY rowid DESC LIMIT ?"
            )
            async with self.conn.execute(sql, [*args, int(limit)]) as cur:
                found.extend(dict(row) for row in await cur.fetchall())
        found.sort(key=lambda row: int(row["row"]), reverse=True)
        return found[:limit]

    async def timeline_running_since(self, session_key: str) -> int | None:
        """When the session's running turn started, or ``None`` when none runs.

        One read of ``idx_agent_tasks_session_status`` (the newest ``running``
        row). An in-progress transcript row written before this time belongs
        to an earlier turn that never finished.
        """
        sql = (
            "SELECT started_at, created_at FROM agent_tasks "
            "WHERE session_key = ? AND status = ? ORDER BY rowid DESC LIMIT 1"
        )
        args = [canonicalize_session_key(session_key), AgentTaskStatus.RUNNING.value]
        async with self.conn.execute(sql, args) as cur:
            row = await cur.fetchone()
        if row is None:
            return None
        return int(row[0] if row[0] is not None else row[1])

    async def timeline_recent_tasks(
        self,
        *,
        limit: int,
        bound: tuple[int, int] | None = None,
        inclusive: bool = False,
    ) -> list[dict[str, Any]]:
        """Every session's task rows, the latest changed first.

        One read per task status, each walking ``idx_agent_tasks_status_updated``
        (``updated_at``, then ``rowid``) and stopping at *limit*; merged by
        ``(updated_at, rowid)``. *bound* is such a pair.
        """
        found: list[dict[str, Any]] = []
        for status in AgentTaskStatus:
            args: list[Any] = [status.value]
            where = "status = ?"
            if bound is not None:
                updated, row = int(bound[0]), int(bound[1])
                op = ">" if inclusive else ">="
                where += f" AND updated_at <= ? AND NOT (updated_at = ? AND rowid {op} ?)"
                args += [updated, updated, row]
            sql = (
                f"SELECT {_TIMELINE_TASK_COLUMNS} FROM agent_tasks "
                f"WHERE {where} ORDER BY updated_at DESC, rowid DESC LIMIT ?"
            )
            async with self.conn.execute(sql, [*args, int(limit)]) as cur:
                found.extend(dict(row) for row in await cur.fetchall())
        found.sort(key=lambda row: (int(row["updated_at"]), int(row["row"])), reverse=True)
        return found[:limit]

    async def timeline_children(
        self,
        parent_key: str,
        *,
        limit: int,
        bound: tuple[int, int] | None = None,
        inclusive: bool = False,
    ) -> list[dict[str, Any]]:
        """Sessions *parent_key* spawned, the latest spawned first.

        Walks ``idx_sessions_spawned_by`` (``created_at``, then ``rowid``);
        *bound* is such a pair. ``origin_kind`` is the row's ``origin.kind``
        (``acp`` for a coding-agent session).
        """
        args: list[Any] = [canonicalize_session_key(parent_key)]
        where = "spawned_by = ?"
        if bound is not None:
            created, row = int(bound[0]), int(bound[1])
            op = ">" if inclusive else ">="
            where += f" AND created_at <= ? AND NOT (created_at = ? AND rowid {op} ?)"
            args += [created, created, row]
        sql = (
            "SELECT rowid AS row, session_key, agent_id, created_at, ended_at, status, "
            "CASE WHEN json_valid(origin) THEN json_extract(origin, '$.kind') END AS origin_kind "
            f"FROM sessions WHERE {where} ORDER BY created_at DESC, rowid DESC LIMIT ?"
        )
        async with self.conn.execute(sql, [*args, int(limit)]) as cur:
            return [dict(row) for row in await cur.fetchall()]

    async def timeline_summaries(
        self,
        session_id: str,
        *,
        limit: int,
        bound: int | None = None,
        inclusive: bool = False,
    ) -> list[dict[str, Any]]:
        """A transcript's compactions, the latest first, by ``idx_summaries_session_id``.

        The counts only, never the summary's text.
        """
        args: list[Any] = [session_id]
        where = "session_id = ?"
        if bound is not None:
            where += " AND id <= ?" if inclusive else " AND id < ?"
            args.append(int(bound))
        sql = (
            "SELECT id, created_at, trigger_reason, removed_count, kept_count, "
            "tokens_before, tokens_after FROM session_summaries "
            f"WHERE {where} ORDER BY id DESC LIMIT ?"
        )
        async with self.conn.execute(sql, [*args, int(limit)]) as cur:
            return [dict(row) for row in await cur.fetchall()]

    # ── Transcript CRUD ──────────────────────────────────────────────────────

    @_serialized_write
    async def append_transcript_entry(
        self,
        entry: TranscriptEntry,
        *,
        expected_epoch: int | None = None,
        replaces_message_id: str | None = None,
        if_absent: bool = False,
        write_token: TurnWriteToken | None = None,
    ) -> bool:
        """Insert *entry*; with *replaces_message_id*, swap that row out for it.

        The replaced row(s) of the same session are deleted in the same
        transaction as the insert, so a reader (or a crash) sees either the
        old row or the new one, never both and never neither. A refused
        insert (stale epoch, revoked token) rolls the delete back too.

        With *if_absent* the entry's ``message_id`` is its identity: when the
        session already holds a row with that id, nothing is inserted and
        ``False`` is returned ("already stored"). A writer that retries, or
        that cannot tell whether an earlier attempt committed, can append
        again without ever storing the row twice. Returns ``True`` when the
        row was inserted.

        *write_token* is the writing turn's permission to store the row
        (:mod:`agentos.session.turn_write`). It is checked when the
        transaction begins and again right before the commit: a write whose
        turn gave up on it meanwhile raises :class:`TurnWriteRefusedError`
        and stores nothing, however late it gets here. Once the commit has
        begun the token is sealed, and the turn can no longer revoke it.
        """
        if write_token is None:
            return await self._append_transcript_entry(
                entry,
                expected_epoch=expected_epoch,
                replaces_message_id=replaces_message_id,
                if_absent=if_absent,
                write_token=None,
            )
        if not write_token.enter():
            raise TurnWriteRefusedError(_turn_write_refusal(entry))
        committed: bool | None = False
        try:
            inserted = await self._append_transcript_entry(
                entry,
                expected_epoch=expected_epoch,
                replaces_message_id=replaces_message_id,
                if_absent=if_absent,
                write_token=write_token,
            )
            committed = True
            return inserted
        except asyncio.CancelledError:
            # The writer was cancelled under a statement the database thread
            # still runs: whether a commit landed is not known here.
            committed = None
            raise
        finally:
            write_token.leave(committed=committed)

    async def _commit_turn_write(
        self, entry: TranscriptEntry, write_token: TurnWriteToken | None
    ) -> None:
        """Commit an append, unless its turn gave up on it meanwhile.

        Sealing and the commit call are not separated by an await, so a
        revoke lands either before the seal (refused here, rolled back by
        the caller) or after it (too late: the commit is under way).
        """
        if write_token is not None and not write_token.seal():
            raise TurnWriteRefusedError(_turn_write_refusal(entry))
        await self.conn.commit()

    async def _append_transcript_entry(
        self,
        entry: TranscriptEntry,
        *,
        expected_epoch: int | None,
        replaces_message_id: str | None,
        if_absent: bool,
        write_token: TurnWriteToken | None,
    ) -> bool:
        entry.session_key = canonicalize_session_key(entry.session_key)
        data = entry.model_dump(exclude={"id"})
        cols = list(data.keys())
        placeholders = ", ".join("?" for _ in cols)
        values = [_serialize(data[c]) for c in cols]

        if replaces_message_id:
            await self.conn.execute(
                "DELETE FROM transcript_entries WHERE session_id = ? AND message_id = ?",
                (entry.session_id, replaces_message_id),
            )

        if if_absent:
            # One statement: the epoch guard (when given) and the identity
            # check are evaluated with the insert, no await in between.
            guards = [
                "NOT EXISTS (SELECT 1 FROM transcript_entries"
                " WHERE session_id = ? AND message_id = ?)"
            ]
            params: list[Any] = [entry.session_id, entry.message_id]
            if expected_epoch is not None:
                guards.append("EXISTS (SELECT 1 FROM sessions WHERE session_key = ? AND epoch = ?)")
                params += [entry.session_key, expected_epoch]
            insert_sql = (
                f"INSERT INTO transcript_entries ({', '.join(cols)}) "
                f"SELECT {placeholders} WHERE {' AND '.join(guards)}"
            )
            async with self.conn.execute(insert_sql, values + params) as cur:
                inserted = cur.rowcount or 0
            if inserted == 0:
                async with self.conn.execute(
                    "SELECT 1 FROM transcript_entries WHERE session_id = ? AND message_id = ?",
                    (entry.session_id, entry.message_id),
                ) as cur:
                    already = await cur.fetchone() is not None
                if not already:
                    async with self.conn.execute(
                        "SELECT epoch FROM sessions WHERE session_key = ?",
                        (entry.session_key,),
                    ) as cur2:
                        row = await cur2.fetchone()
                    actual = int(row[0]) if row is not None else None
                    raise StaleEpochError(
                        f"Epoch mismatch for {entry.session_key}: "
                        f"expected {expected_epoch}, got {actual}"
                    )
            await self._commit_turn_write(entry, write_token)
            return inserted > 0

        if expected_epoch is not None:
            # Atomic guard: INSERT only when the session epoch matches.
            # The INSERT ... SELECT WHERE EXISTS form is a single SQL statement so
            # SQLite evaluates the epoch check and the row insertion atomically
            # (no await between SELECT and INSERT, so no TOCTOU within the
            # single-process asyncio event loop).
            # If 0 rows are affected the epoch has advanced (reset fired) → stale.
            insert_sql = (
                f"INSERT INTO transcript_entries ({', '.join(cols)}) "
                f"SELECT {placeholders} "
                f"WHERE EXISTS ("
                f"  SELECT 1 FROM sessions "
                f"  WHERE session_key = ? AND epoch = ?"
                f")"
            )
            async with self.conn.execute(
                insert_sql, values + [entry.session_key, expected_epoch]
            ) as cur:
                inserted = cur.rowcount or 0
            if inserted == 0:
                # Fetch actual epoch for the error message (best-effort).
                async with self.conn.execute(
                    "SELECT epoch FROM sessions WHERE session_key = ?",
                    (entry.session_key,),
                ) as cur2:
                    row = await cur2.fetchone()
                actual = int(row[0]) if row is not None else None
                raise StaleEpochError(
                    f"Epoch mismatch for {entry.session_key}: "
                    f"expected {expected_epoch}, got {actual}"
                )
            await self._commit_turn_write(entry, write_token)
        else:
            sql = f"INSERT INTO transcript_entries ({', '.join(cols)}) VALUES ({placeholders})"
            await self.conn.execute(sql, values)
            await self._commit_turn_write(entry, write_token)
        return True

    async def get_transcript(
        self, session_id: str, limit: int | None = None, offset: int = 0
    ) -> list[TranscriptEntry]:
        # SQLite requires LIMIT before OFFSET; use -1 for unlimited
        limit_val = limit if limit is not None else -1
        sql = (
            "SELECT * FROM transcript_entries WHERE session_id = ? "
            "ORDER BY created_at ASC, id ASC LIMIT ? OFFSET ?"
        )
        async with self.conn.execute(sql, (session_id, limit_val, offset)) as cur:
            rows = await cur.fetchall()
        return [TranscriptEntry(**_deserialize_row(dict(r))) for r in rows]

    async def get_canonical_transcript(
        self, session_id: str, limit: int | None = None, offset: int = 0
    ) -> list[TranscriptEntry]:
        """Return archived compacted rows plus the active transcript tail.

        Provider replay intentionally keeps using get_transcript(). This API is
        for recovery, diagnostics, and future provider-view construction where
        the raw transcript needs to survive destructive compaction rewrites.
        """
        limit_val = limit if limit is not None else -1
        sql = """
            SELECT
                original_entry_id AS id,
                session_id,
                session_key,
                message_id,
                role,
                content,
                tool_calls,
                tool_call_id,
                reasoning_content,
                turn_usage,
                created_at,
                token_count,
                provenance_kind,
                provenance_origin_session_id,
                provenance_source_session_key,
                provenance_source_channel,
                provenance_source_tool,
                schema_version,
                provider_messages,
                provenance_envelope,
                idempotency_key
            FROM compacted_transcript_entries
            WHERE session_id = ?
            UNION ALL
            SELECT
                id,
                session_id,
                session_key,
                message_id,
                role,
                content,
                tool_calls,
                tool_call_id,
                reasoning_content,
                turn_usage,
                created_at,
                token_count,
                provenance_kind,
                provenance_origin_session_id,
                provenance_source_session_key,
                provenance_source_channel,
                provenance_source_tool,
                schema_version,
                provider_messages,
                provenance_envelope,
                idempotency_key
            FROM transcript_entries
            WHERE session_id = ?
            ORDER BY created_at ASC, id ASC
            LIMIT ? OFFSET ?
        """
        async with self.conn.execute(sql, (session_id, session_id, limit_val, offset)) as cur:
            rows = await cur.fetchall()
        return [TranscriptEntry(**_deserialize_row(dict(r))) for r in rows]

    @_serialized_write
    async def copy_compacted_transcript_entries(
        self,
        *,
        source_session_id: str,
        target_session_id: str,
        target_session_key: str,
    ) -> None:
        """Copy archived compacted transcript rows into a forked session."""
        await self.conn.execute(
            """
            INSERT INTO compacted_transcript_entries (
                session_id,
                session_key,
                compaction_id,
                compaction_index,
                original_entry_id,
                message_id,
                role,
                content,
                tool_calls,
                tool_call_id,
                reasoning_content,
                turn_usage,
                created_at,
                token_count,
                provenance_kind,
                provenance_origin_session_id,
                provenance_source_session_key,
                provenance_source_channel,
                provenance_source_tool,
                archived_at,
                schema_version,
                provider_messages,
                provenance_envelope,
                idempotency_key
            )
            SELECT
                ?,
                ?,
                compaction_id,
                compaction_index,
                original_entry_id,
                message_id,
                role,
                content,
                tool_calls,
                tool_call_id,
                reasoning_content,
                turn_usage,
                created_at,
                token_count,
                provenance_kind,
                provenance_origin_session_id,
                provenance_source_session_key,
                provenance_source_channel,
                provenance_source_tool,
                archived_at,
                schema_version,
                provider_messages,
                provenance_envelope,
                idempotency_key
            FROM compacted_transcript_entries
            WHERE session_id = ?
            ORDER BY created_at ASC, original_entry_id ASC, id ASC
            """,
            (target_session_id, target_session_key, source_session_id),
        )
        await self.conn.commit()

    async def count_transcript_entries(self, session_id: str) -> int:
        async with self.conn.execute(
            "SELECT COUNT(*) FROM transcript_entries WHERE session_id = ?", (session_id,)
        ) as cur:
            row = await cur.fetchone()
        return row[0] if row else 0

    async def count_transcript_entries_batch(self, session_ids: list[str]) -> dict[str, int]:
        """Count transcript entries for many sessions in one round trip.

        Used by ``sessions.list`` (rpc_sessions.py) to avoid the N+1 pattern
        where the previous implementation awaited ``count_transcript_entries``
        once per row. Returns ``{session_id: count}`` with missing ids
        explicitly defaulted to 0. The single-id ``count_transcript_entries``
        is kept for backward compatibility with other callers.

        Chunk size 500 stays well below SQLite's default
        ``SQLITE_MAX_VARIABLE_NUMBER`` (999 since 3.32) with headroom.
        """
        if not session_ids:
            return {}
        chunk = 500
        result: dict[str, int] = {}
        for i in range(0, len(session_ids), chunk):
            batch = session_ids[i : i + chunk]
            placeholders = ",".join(["?"] * len(batch))
            sql = (
                f"SELECT session_id, COUNT(*) FROM transcript_entries "
                f"WHERE session_id IN ({placeholders}) GROUP BY session_id"
            )
            async with self.conn.execute(sql, batch) as cur:
                rows = await cur.fetchall()
            for sid, cnt in rows:
                result[sid] = cnt
        for sid in session_ids:
            result.setdefault(sid, 0)
        return result

    @_serialized_write
    async def delete_transcript(self, session_id: str) -> None:
        await self.conn.execute(
            "DELETE FROM transcript_entries WHERE session_id = ?", (session_id,)
        )
        await self.conn.execute(
            "DELETE FROM compacted_transcript_entries WHERE session_id = ?",
            (session_id,),
        )
        await self.conn.commit()

    @_serialized_write
    async def delete_transcript_entry(self, session_id: str, message_id: str) -> bool:
        """Delete a single transcript entry by ``message_id``.

        Returns True iff a row was actually removed. Used to roll back an
        ``append_message`` whose follow-up enqueue failed (e.g. the agent task
        queue is full), so the client can safely retry without leaving a
        ghost user turn behind.
        """
        async with self.conn.execute(
            "DELETE FROM transcript_entries WHERE session_id = ? AND message_id = ?",
            (session_id, message_id),
        ) as cur:
            removed = cur.rowcount or 0
        await self.conn.commit()
        return removed > 0

    @_serialized_write
    async def delete_summaries(self, session_id: str) -> None:
        await self.conn.execute("DELETE FROM session_summaries WHERE session_id = ?", (session_id,))
        await self.conn.commit()

    async def get_recent_transcript(self, session_id: str, n: int) -> list[TranscriptEntry]:
        """Return the most recent n entries, ordered oldest-first."""
        sql = (
            "SELECT * FROM (SELECT * FROM transcript_entries WHERE session_id = ? "
            "ORDER BY created_at DESC, id DESC LIMIT ?) ORDER BY created_at ASC, id ASC"
        )
        async with self.conn.execute(sql, (session_id, n)) as cur:
            rows = await cur.fetchall()
        return [TranscriptEntry(**_deserialize_row(dict(r))) for r in rows]

    # ── SessionSummary CRUD ──────────────────────────────────────────────────

    @_serialized_write
    async def save_summary(self, summary: SessionSummary) -> SessionSummary:
        """Persist a compaction summary. Sets compaction_index automatically."""
        _next_idx_sql = (
            "SELECT COALESCE(MAX(compaction_index), -1) + 1 "
            "FROM session_summaries WHERE session_id = ?"
        )
        async with self.conn.execute(_next_idx_sql, (summary.session_id,)) as cur:
            row = await cur.fetchone()
        summary.compaction_index = row[0] if row else 0

        data = summary.model_dump(exclude={"id"})
        cols = list(data.keys())
        placeholders = ", ".join("?" for _ in cols)
        values = [_serialize(data[c]) for c in cols]
        async with self.conn.execute(
            f"INSERT INTO session_summaries ({', '.join(cols)}) VALUES ({placeholders})",
            values,
        ) as cur:
            summary.id = cur.lastrowid
        await self.conn.commit()
        return summary

    async def _archive_transcript_entries(
        self,
        *,
        node: SessionNode,
        entries: list[TranscriptEntry],
        compaction_id: str | None,
        compaction_index: int | None,
    ) -> None:
        if not entries:
            return
        archived_at = _now_ms()
        for entry in entries:
            entry_data = entry.model_dump(exclude={"id"})
            entry_data["session_id"] = node.session_id
            entry_data["session_key"] = node.session_key
            archive_data: dict[str, Any] = {
                "session_id": entry_data.pop("session_id"),
                "session_key": entry_data.pop("session_key"),
                "compaction_id": compaction_id,
                "compaction_index": compaction_index,
                "original_entry_id": entry.id,
                **entry_data,
                "archived_at": archived_at,
            }
            cols = list(archive_data.keys())
            placeholders = ", ".join("?" for _ in cols)
            values = [_serialize(archive_data[c]) for c in cols]
            await self.conn.execute(
                "INSERT INTO compacted_transcript_entries "
                f"({', '.join(cols)}) VALUES ({placeholders})",
                values,
            )

    @_serialized_write
    async def rewrite_compacted_session(
        self,
        *,
        node: SessionNode,
        summary: SessionSummary | None,
        entries: list[TranscriptEntry],
        context_states: list[SessionContextState] | None = None,
        archived_entries: list[TranscriptEntry] | None = None,
    ) -> None:
        """Atomically persist a compaction rewrite for one session."""
        node.session_key = canonicalize_session_key(node.session_key)
        node.agent_id = normalize_agent_id(node.agent_id)

        await self.conn.execute("BEGIN IMMEDIATE")
        try:
            if summary is not None:
                summary.session_id = node.session_id
                summary.session_key = node.session_key
                async with self.conn.execute(
                    "SELECT COALESCE(MAX(compaction_index), -1) + 1 "
                    "FROM session_summaries WHERE session_id = ?",
                    (summary.session_id,),
                ) as cur:
                    row = await cur.fetchone()
                summary.compaction_index = row[0] if row else 0

            await self._archive_transcript_entries(
                node=node,
                entries=archived_entries or [],
                compaction_id=summary.compaction_id if summary is not None else None,
                compaction_index=summary.compaction_index if summary is not None else None,
            )

            await self.conn.execute(
                "DELETE FROM transcript_entries WHERE session_id = ?",
                (node.session_id,),
            )

            if summary is not None:
                summary_data = summary.model_dump(exclude={"id"})
                summary_cols = list(summary_data.keys())
                summary_placeholders = ", ".join("?" for _ in summary_cols)
                summary_values = [_serialize(summary_data[c]) for c in summary_cols]
                async with self.conn.execute(
                    "INSERT INTO session_summaries "
                    f"({', '.join(summary_cols)}) VALUES ({summary_placeholders})",
                    summary_values,
                ) as cur:
                    summary.id = cur.lastrowid

            for state in context_states or []:
                state.session_id = node.session_id
                state.session_key = node.session_key
                state_data = state.model_dump(exclude={"id"})
                state_cols = list(state_data.keys())
                state_placeholders = ", ".join("?" for _ in state_cols)
                state_values = [_serialize(state_data[c]) for c in state_cols]
                async with self.conn.execute(
                    "INSERT INTO session_context_states "
                    f"({', '.join(state_cols)}) VALUES ({state_placeholders})",
                    state_values,
                ) as cur:
                    state.id = cur.lastrowid

            for entry in entries:
                entry.session_id = node.session_id
                entry.session_key = node.session_key
                entry_data = entry.model_dump(exclude={"id"})
                entry_cols = list(entry_data.keys())
                entry_placeholders = ", ".join("?" for _ in entry_cols)
                entry_values = [_serialize(entry_data[c]) for c in entry_cols]
                await self.conn.execute(
                    "INSERT INTO transcript_entries "
                    f"({', '.join(entry_cols)}) VALUES ({entry_placeholders})",
                    entry_values,
                )

            node_data = node.model_dump()
            node_cols = list(node_data.keys())
            node_placeholders = ", ".join("?" for _ in node_cols)
            node_values = [_serialize(node_data[c]) for c in node_cols]
            await self.conn.execute(
                f"INSERT INTO sessions ({', '.join(node_cols)}) VALUES ({node_placeholders}) "
                f"ON CONFLICT(session_key) DO UPDATE SET {_session_snapshot_updates(node_cols)}",
                node_values,
            )
            await self.conn.commit()
        except Exception:
            await self.conn.rollback()
            raise

    async def get_latest_summary(self, session_id: str) -> SessionSummary | None:
        async with self.conn.execute(
            "SELECT * FROM session_summaries WHERE session_id = ? "
            "ORDER BY compaction_index DESC LIMIT 1",
            (session_id,),
        ) as cur:
            row = await cur.fetchone()
        if row is None:
            return None
        return SessionSummary(**_deserialize_row(dict(row)))

    async def get_all_summaries(self, session_id: str) -> list[SessionSummary]:
        async with self.conn.execute(
            "SELECT * FROM session_summaries WHERE session_id = ? ORDER BY compaction_index ASC",
            (session_id,),
        ) as cur:
            rows = await cur.fetchall()
        return [SessionSummary(**_deserialize_row(dict(r))) for r in rows]

    async def list_degraded_summaries(
        self,
        *,
        session_key_prefix: str | None = None,
        limit: int = 50,
    ) -> list[SessionSummary]:
        clauses = ["flush_receipt_status IN ('degraded_forensic', 'failed_retryable')"]
        params: list[Any] = []
        if session_key_prefix:
            clauses.append("session_key LIKE ?")
            params.append(f"{session_key_prefix}%")
        params.append(limit)
        sql = (
            "SELECT * FROM session_summaries "
            f"WHERE {' AND '.join(clauses)} "
            "ORDER BY created_at ASC LIMIT ?"
        )
        async with self.conn.execute(sql, params) as cur:
            rows = await cur.fetchall()
        return [SessionSummary(**_deserialize_row(dict(r))) for r in rows]

    async def get_compacted_transcript_entries(
        self,
        *,
        session_id: str,
        compaction_id: str,
    ) -> list[TranscriptEntry]:
        sql = """
            SELECT
                original_entry_id AS id,
                session_id,
                session_key,
                message_id,
                role,
                content,
                tool_calls,
                tool_call_id,
                reasoning_content,
                turn_usage,
                created_at,
                token_count,
                provenance_kind,
                provenance_origin_session_id,
                provenance_source_session_key,
                provenance_source_channel,
                provenance_source_tool,
                schema_version,
                provider_messages,
                provenance_envelope,
                idempotency_key
            FROM compacted_transcript_entries
            WHERE session_id = ? AND compaction_id = ?
            ORDER BY created_at ASC, original_entry_id ASC, id ASC
        """
        async with self.conn.execute(sql, (session_id, compaction_id)) as cur:
            rows = await cur.fetchall()
        return [TranscriptEntry(**_deserialize_row(dict(r))) for r in rows]

    @_serialized_write
    async def update_summary_flush_receipt_status(
        self,
        summary_id: int,
        status: str,
    ) -> None:
        await self.conn.execute(
            "UPDATE session_summaries SET flush_receipt_status = ? WHERE id = ?",
            (status, summary_id),
        )
        await self.conn.commit()

    @_serialized_write
    async def update_summary_flush_receipt_status_by_compaction(
        self,
        *,
        session_key: str,
        compaction_id: str,
        status: str,
    ) -> int:
        cur = await self.conn.execute(
            """
            UPDATE session_summaries
            SET flush_receipt_status = ?
            WHERE session_key = ? AND compaction_id = ?
            """,
            (status, canonicalize_session_key(session_key), compaction_id),
        )
        await self.conn.commit()
        return int(cur.rowcount or 0)

    # ── SessionContextState CRUD ─────────────────────────────────────────────

    @_serialized_write
    async def save_context_state(self, state: SessionContextState) -> SessionContextState:
        """Persist portable or provider-native context state for later replay."""
        state.session_key = canonicalize_session_key(state.session_key)
        data = state.model_dump(exclude={"id"})
        cols = list(data.keys())
        placeholders = ", ".join("?" for _ in cols)
        values = [_serialize(data[c]) for c in cols]
        async with self.conn.execute(
            f"INSERT INTO session_context_states ({', '.join(cols)}) VALUES ({placeholders})",
            values,
        ) as cur:
            state.id = cur.lastrowid
        await self.conn.commit()
        return state

    async def get_context_states(
        self,
        session_key: str,
        *,
        provider: str | None = None,
        state_kind: str | None = None,
        valid_only: bool = True,
    ) -> list[SessionContextState]:
        session_key = canonicalize_session_key(session_key)
        clauses = ["session_key = ?"]
        params: list[Any] = [session_key]
        if provider is not None:
            clauses.append("provider = ?")
            params.append(provider)
        if state_kind is not None:
            clauses.append("state_kind = ?")
            params.append(state_kind)
        if valid_only:
            clauses.append("valid = 1")
        where = " AND ".join(clauses)
        async with self.conn.execute(
            f"SELECT * FROM session_context_states WHERE {where} ORDER BY created_at ASC, id ASC",
            params,
        ) as cur:
            rows = await cur.fetchall()
        return [SessionContextState(**_deserialize_row(dict(row))) for row in rows]

    @_serialized_write
    async def invalidate_context_states(
        self,
        session_key: str,
        *,
        provider: str | None = None,
        state_kind: str | None = None,
        reason: str = "invalidated",
    ) -> int:
        session_key = canonicalize_session_key(session_key)
        clauses = ["session_key = ?", "valid = 1"]
        params: list[Any] = [session_key]
        if provider is not None:
            clauses.append("provider = ?")
            params.append(provider)
        if state_kind is not None:
            clauses.append("state_kind = ?")
            params.append(state_kind)
        async with self.conn.execute(
            "UPDATE session_context_states "
            "SET valid = 0, invalid_reason = ? "
            f"WHERE {' AND '.join(clauses)}",
            [reason, *params],
        ) as cur:
            changed = cur.rowcount or 0
        await self.conn.commit()
        return int(changed)

    # ── FTS5 Search ──────────────────────────────────────────────────────

    @staticmethod
    def fts_query_terms(raw: str) -> tuple[list[str], list[str]]:
        """Split a user query into ``(indexed_terms, short_terms)``.

        Only word characters survive -- every FTS5 operator and quote is
        punctuation -- so a term can be quoted into a MATCH expression as a
        literal. Terms are deduplicated in order and capped at
        :data:`_FTS_MAX_TERMS`. ``short_terms`` are the ones below the
        tokenizer's floor (three characters under ``trigram``), which the
        index cannot answer and :meth:`search_transcript` scans for instead.
        """
        seen: dict[str, None] = {}
        for token in _WORD_RE.findall(raw):
            seen.setdefault(token, None)
        tokens = list(seen)[:_FTS_MAX_TERMS]
        indexed = [t for t in tokens if len(t) >= _FTS_MIN_INDEXED_TERM_CHARS]
        short = [t for t in tokens if len(t) < _FTS_MIN_INDEXED_TERM_CHARS]
        return indexed, short

    @staticmethod
    def sanitize_fts_query(raw: str) -> str:
        """Build the FTS5 MATCH expression for a user query.

        Each indexable term is quoted as a literal and the terms are joined
        with ``OR``: a natural-language query is a bag of words, and the best
        document is the one matching most of them, which ``bm25`` ranking
        puts first. Joining with implicit AND required *every* word --
        ``migration plan for postgres`` found nothing in a transcript that
        lacked only ``for`` (#2897). ``'""'`` (matches nothing) when no term
        reaches the index.
        """
        indexed, _short = SessionStorage.fts_query_terms(raw)
        if not indexed:
            return '""'
        return " OR ".join(f'"{t}"' for t in indexed)

    async def search_transcript(
        self,
        query: str,
        session_id: str | None = None,
        limit: int = 20,
    ) -> list[dict[str, Any]]:
        """Full-text search across transcript entries.

        ``session_id`` accepts either the internal session UUID or the
        public ``session_key`` -- agents only ever see the key (it is what
        the results carry), so filtering on the UUID column alone would make
        every key-scoped search come back empty. Returns dicts with:
        id, session_key, role, snippet, created_at.

        Terms the index can answer go through FTS5, ranked by ``bm25``. A
        query made only of terms below the tokenizer's floor (``go``, ``db``,
        a two-character CJK word) is answered by a ``LIKE`` scan over the
        entries instead of by nothing: the transcript store is small enough
        that a scan for a rare query beats a silent miss. That scan matches
        every case form of the term (:func:`_like_case_forms`), because
        SQLite's ``LIKE`` folds only ASCII while the index path folds the
        whole Unicode range. Snippets are cut
        in Python around the first matching term for both paths, so they are
        the same shape whichever answered.
        """
        indexed, short = self.fts_query_terms(query)
        if not indexed and not short:
            return []

        params: list[Any] = []
        clauses: list[str] = []
        if indexed:
            source = "FROM transcript_fts f JOIN transcript_entries t ON f.rowid = t.id "
            clauses.append("f.content MATCH ?")
            params.append(self.sanitize_fts_query(query))
            order = "ORDER BY f.rank"
        else:
            source = "FROM transcript_entries t "
            patterns = [
                f"%{_escape_like(form)}%" for term in short for form in _like_case_forms(term)
            ]
            likes = " OR ".join("t.content LIKE ? ESCAPE '\\'" for _ in patterns)
            clauses.append(f"({likes})")
            params.extend(patterns)
            order = "ORDER BY t.created_at DESC, t.id DESC"
        if session_id:
            clauses.append("(t.session_id = ? OR t.session_key = ?)")
            params.extend([session_id, canonicalize_session_key(session_id)])
        sql = (
            "SELECT t.id, t.session_key, t.role, t.created_at, t.content "
            f"{source}"
            f"WHERE {' AND '.join(clauses)} "
            f"{order} LIMIT ?"
        )
        params.append(limit)

        async with self.conn.execute(sql, params) as cur:
            rows = await cur.fetchall()
        # Short terms did not reach the index but are still part of the
        # question, so they are marked in the snippet like the rest.
        terms = indexed + short
        results: list[dict[str, Any]] = []
        for row in rows:
            record = dict(row)
            content = record.pop("content") or ""
            record["snippet"] = _snippet_around(str(content), terms)
            results.append(record)
        return results

    async def __aenter__(self) -> SessionStorage:
        await self.connect()
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.close()


def _setup_proposal_value(name: str, value: Any) -> Any:
    if name in _SETUP_PROPOSAL_JSON_COLUMNS:
        return None if value is None else json.dumps(value, ensure_ascii=False, sort_keys=True)
    return value


def _setup_proposal_row(row: Any) -> dict[str, Any]:
    data = dict(zip(_SETUP_PROPOSAL_COLUMNS, tuple(row), strict=True))
    for name in _SETUP_PROPOSAL_JSON_COLUMNS:
        raw = data[name]
        data[name] = json.loads(raw) if raw is not None else None
    return data


def _session_snapshot_updates(columns: list[str]) -> str:
    """The ``ON CONFLICT ... DO UPDATE SET`` list for writing a session row back.

    Whoever writes a whole row back read it some time ago, so the columns with
    a setter of their own keep the value the row has now: ``pinned_at``
    (``set_session_pinned_at``; the ``session_pin`` tool pins the very session
    whose turn is running) and ``lifecycle`` (``set_session_lifecycle``; a
    turn or a compaction that read the row before it was closed must not
    reopen it). ``epoch`` can only increase.
    """
    updates: list[str] = []
    for column in columns:
        if column in ("session_key", "pinned_at", "lifecycle"):
            continue
        if column == "epoch":
            updates.append("epoch = MAX(sessions.epoch, excluded.epoch)")
        else:
            updates.append(f"{column}=excluded.{column}")
    return ", ".join(updates)


def _turn_delivery_row(row: Any) -> dict[str, Any]:
    data = dict(zip(_TURN_DELIVERY_COLUMNS, tuple(row), strict=True))
    try:
        payload = json.loads(data["payload"]) if data["payload"] else {}
    except (TypeError, ValueError):
        payload = {}
    data["payload"] = payload if isinstance(payload, dict) else {}
    return data
