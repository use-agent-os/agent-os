"""Per-session token usage tracking and cost estimation."""

from __future__ import annotations

import os
import re
import sqlite3
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import contextmanager, suppress
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
from typing import Any, NamedTuple

import structlog

from agentos.session.keys import normalize_agent_id
from agentos.util.bounded_registry import BoundedRegistry

from .pricing import calculate_cost_usd, lookup_price

log = structlog.get_logger(__name__)

DEFAULT_TURN_RESERVATION_USD = 0.25
"""Headroom held for one in-flight turn when no ``turn_reservation`` is set.

Sized as "one expensive turn": large enough that a concurrent fan-out cannot
all clear the same ceiling, small enough that it only ever bites within a
quarter of a dollar of a configured limit.
"""

_PENDING_EPSILON = 1e-9
"""Below this, a released reservation's float dust is treated as zero."""


def parse_session_key_scope(session_key: str) -> tuple[str, str]:
    """Parse (agent_id, channel) from session_key."""
    key = str(session_key or "").strip()
    if key.startswith("subagent:"):
        key = key[9:]
    if not key.startswith("agent:"):
        return "main", "system"

    parts = key.split(":")
    if len(parts) < 3:
        return "main", "system"

    agent_id = normalize_agent_id(parts[1])
    channel = parts[2]
    # Normalize channel names: if it is main/webchat/direct/subagent/etc.
    if channel in {"main", "direct", "subagent"}:
        channel = "system"
    elif channel == "webchat":
        channel = "webchat"
    return agent_id, channel


def _scope_ceiling(config: Any, field: str, scope_id: str) -> float | None:
    """Read one per-scope ceiling from a budgets config, tolerating absence.

    ``config`` is typed loosely because the engine must not import gateway
    config; anything exposing the documented ``[budgets]`` field names works.
    """
    mapping = getattr(config, field, None)
    if not isinstance(mapping, dict):
        return None
    amount = mapping.get(scope_id)
    return float(amount) if amount is not None else None


@dataclass(frozen=True)
class _BudgetCheck:
    """One configured ceiling, resolved against the current ledger state."""

    scope: str
    """Log-event scope name (``session``, ``daily``, ``agent_daily``, ...)."""

    label: str
    """Operator-facing scope name used in the refusal or warning sentence."""

    warn_key: str
    """Dedupe key so a warning fires once per scope per day/session."""

    pending_key: tuple[str, str]
    """``(scope_kind, scope_id)`` this scope's in-flight reservations book to."""

    spend: float
    """Recorded spend for this scope, in dollars."""

    limit: float | None
    """Hard ceiling, or None when only a warn threshold is configured."""

    warn: float | None
    """Warn threshold, or None when only a hard ceiling is configured."""


_current_usage_scope: ContextVar[str | None] = ContextVar(
    "agentos_usage_scope",
    default=None,
)

_current_tool_name: ContextVar[str | None] = ContextVar(
    "agentos_current_tool_name",
    default=None,
)

_current_skill_name: ContextVar[str | None] = ContextVar(
    "agentos_current_skill_name",
    default=None,
)


@contextmanager
def usage_scope(scope_key: str | None) -> Iterator[None]:
    """Attribute UsageTracker.add calls in this context to scope_key."""
    if not scope_key:
        yield
        return
    token = _current_usage_scope.set(scope_key)
    try:
        yield
    finally:
        _current_usage_scope.reset(token)


def _estimate_cost(
    model_id: str,
    provider_id: str,
    *,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int,
    cache_write_tokens: int,
) -> float:
    """Pricing-table estimate for one provider call."""
    return calculate_cost_usd(
        lookup_price(model_id, provider_id=provider_id),
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_input_tokens=cache_read_tokens,
        cache_write_tokens=cache_write_tokens,
    )


@dataclass
class ModelUsage:
    """Token usage for a single model within a session."""

    model_id: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    # Provider-billed cost accumulated across every raw provider call attributed
    # to this model. New field appended at the end so existing positional
    # callers (ModelUsage(model_id, in, out)) continue to align. When > 0 the
    # model_breakdown serializer prefers this over the pricing-table estimate,
    # avoiding cache-discount drift in the per-model split.
    billed_cost: float = 0.0
    provider_id: str = ""
    # Estimates summed call by call: a price can depend on the length of one
    # prompt, which the token totals no longer show. None until a call is added.
    estimated_cost: float | None = None

    @property
    def cost(self) -> float:
        if self.estimated_cost is not None:
            return self.estimated_cost
        return _estimate_cost(
            self.model_id,
            self.provider_id,
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
            cache_read_tokens=self.cache_read_tokens,
            cache_write_tokens=self.cache_write_tokens,
        )


@dataclass
class SessionUsage:
    """Accumulated token usage and cost for a single session."""

    input_tokens: int = 0
    output_tokens: int = 0
    model_id: str = ""
    _per_model: dict[tuple[str, str], ModelUsage] | None = None
    # New cache counters appended at the end so existing positional callers
    # (e.g. SessionUsage(1, 2, "model")) keep aligning with `model_id`.
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    provider_id: str = ""

    @property
    def cost(self) -> float:
        """Calculate cost in USD based on pricing table."""
        if self._per_model:
            return sum(m.cost for m in self._per_model.values())
        return _estimate_cost(
            self.model_id,
            self.provider_id,
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
            cache_read_tokens=self.cache_read_tokens,
            cache_write_tokens=self.cache_write_tokens,
        )

    @property
    def billed_cost(self) -> float:
        """Sum of provider-billed cost across every model in this session.

        Returns 0.0 when no per-model billed data has been captured (e.g.
        provider returned no cost, or session is estimate-only). Callers
        use this to decide whether the session-level row should display
        the actual billed total or fall back to the pricing-table estimate.
        """
        if not self._per_model:
            return 0.0
        return sum(float(getattr(m, "billed_cost", 0.0) or 0.0) for m in self._per_model.values())

    @property
    def total_cost(self) -> float:
        """Best per-session cost: real billed where available, estimate elsewhere.

        Mixed-source sessions need this so the row total doesn't under-report
        the unbilled portion. For each model: prefer ``mu.billed_cost`` when
        > 0, otherwise contribute the pricing-table estimate ``mu.cost``.
        Sum equals the breakdown's per-model ``costUsd`` sum by construction
        (since the breakdown serializer makes the same per-model decision).
        """
        if not self._per_model:
            return self.cost
        return sum(
            (float(getattr(m, "billed_cost", 0.0) or 0.0) or m.cost)
            for m in self._per_model.values()
        )

    @property
    def cost_source(self) -> str:
        """Aggregate cost source for the session row.

        - ``provider_billed``: every per-model entry has a real billed total.
        - ``mixed``: some models billed, others estimate-only.
        - ``agentos_estimate``: no billed data at all, or provider returned
          no cost for any call.
        """
        if not self._per_model:
            return "agentos_estimate"
        billed_count = sum(
            1 for m in self._per_model.values() if float(getattr(m, "billed_cost", 0.0) or 0.0) > 0
        )
        if billed_count == 0:
            return "agentos_estimate"
        if billed_count == len(self._per_model):
            return "provider_billed"
        return "mixed"

    def add(
        self,
        input_tokens: int,
        output_tokens: int,
        model_id: str = "",
        *,
        cache_read_tokens: int = 0,
        cache_write_tokens: int = 0,
        billed_cost: float = 0.0,
        provider_id: str = "",
        estimated_cost: float | None = None,
    ) -> None:
        """Accumulate one provider call, tracking per-model breakdown.

        ``billed_cost`` is the provider-reported real billed cost for this
        accumulation (typically one provider call). Forwarded into the per-model
        ``ModelUsage`` so the breakdown serializer can return the actual billed
        figure instead of the pricing-table estimate. ``estimated_cost`` is that
        estimate when the caller already has it; it is computed here otherwise.
        """
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens
        self.cache_read_tokens += cache_read_tokens
        self.cache_write_tokens += cache_write_tokens
        if provider_id:
            self.provider_id = provider_id
        mid = model_id or self.model_id
        if mid:
            if self._per_model is None:
                self._per_model = {}
            resolved_provider = str(provider_id or self.provider_id).strip().lower()
            usage_key = (resolved_provider, mid)
            mu = self._per_model.get(usage_key)
            if mu is None:
                mu = ModelUsage(model_id=mid, provider_id=resolved_provider)
                self._per_model[usage_key] = mu
            mu.input_tokens += input_tokens
            mu.output_tokens += output_tokens
            mu.cache_read_tokens += cache_read_tokens
            mu.cache_write_tokens += cache_write_tokens
            mu.billed_cost += billed_cost
            if estimated_cost is None:
                estimated_cost = _estimate_cost(
                    mid,
                    resolved_provider,
                    input_tokens=input_tokens,
                    output_tokens=output_tokens,
                    cache_read_tokens=cache_read_tokens,
                    cache_write_tokens=cache_write_tokens,
                )
            mu.estimated_cost = (mu.estimated_cost or 0.0) + estimated_cost

    @staticmethod
    def _breakdown_cost_fields(mu_or_self: ModelUsage | SessionUsage) -> dict:
        """Pick the canonical cost + source for a single breakdown row.

        Prefer the real provider-billed cost when present; otherwise fall back
        to the local pricing-table estimate. This is what lets the WebUI show
        per-model values that actually sum to the row total without prorating.
        """
        billed = float(getattr(mu_or_self, "billed_cost", 0.0) or 0.0)
        estimate = float(mu_or_self.cost or 0.0)
        if billed > 0:
            return {
                "costUsd": round(billed, 6),
                "billedCostUsd": round(billed, 6),
                "estimatedCostUsd": round(estimate, 6),
                "costSource": "provider_billed",
            }
        return {
            "costUsd": round(estimate, 6),
            "billedCostUsd": 0.0,
            "estimatedCostUsd": round(estimate, 6),
            "costSource": "agentos_estimate" if estimate > 0 else "unavailable",
        }

    @property
    def model_breakdown(self) -> list[dict]:
        """Per-model usage breakdown for RPC serialisation."""
        if not self._per_model:
            if self.model_id:
                return [
                    {
                        "model": self.model_id,
                        "provider": self.provider_id,
                        "inputTokens": self.input_tokens,
                        "outputTokens": self.output_tokens,
                        "cacheReadTokens": self.cache_read_tokens,
                        "cacheWriteTokens": self.cache_write_tokens,
                        **SessionUsage._breakdown_cost_fields(self),
                    }
                ]
            return []
        return [
            {
                "model": mu.model_id,
                "provider": mu.provider_id,
                "inputTokens": mu.input_tokens,
                "outputTokens": mu.output_tokens,
                "cacheReadTokens": mu.cache_read_tokens,
                "cacheWriteTokens": mu.cache_write_tokens,
                **SessionUsage._breakdown_cost_fields(mu),
            }
            # Sort by the canonical cost (billed when present, estimate otherwise)
            # so the row order stays predictable even when some models lack
            # billed data.
            for mu in sorted(
                self._per_model.values(),
                key=lambda m: float(getattr(m, "billed_cost", 0.0) or 0.0) or m.cost,
                reverse=True,
            )
        ]


def _clone_session_usage(usage: SessionUsage) -> SessionUsage:
    clone = SessionUsage(
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        model_id=usage.model_id,
        cache_read_tokens=usage.cache_read_tokens,
        cache_write_tokens=usage.cache_write_tokens,
        provider_id=usage.provider_id,
    )
    if usage._per_model:
        clone._per_model = {
            usage_key: ModelUsage(
                model_id=mu.model_id,
                input_tokens=mu.input_tokens,
                output_tokens=mu.output_tokens,
                cache_read_tokens=mu.cache_read_tokens,
                cache_write_tokens=mu.cache_write_tokens,
                billed_cost=mu.billed_cost,
                provider_id=mu.provider_id,
                estimated_cost=mu.estimated_cost,
            )
            for usage_key, mu in usage._per_model.items()
        }
    return clone


@dataclass
class SessionTotalsSnapshot:
    """Point-in-time aggregate of a session's token usage and cost.

    Embedded in `DoneEvent` so consumers do not need a follow-up
    `usage.status` RPC to render session totals. `None` on `DoneEvent`
    means "no snapshot available" (legacy replay), distinct from a
    populated snapshot whose numeric fields happen to be zero.
    """

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0
    billed_cost: float = 0.0

    @classmethod
    def from_session(cls, usage: SessionUsage) -> SessionTotalsSnapshot:
        return cls(
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_read_tokens=usage.cache_read_tokens,
            cache_write_tokens=usage.cache_write_tokens,
            cost_usd=usage.total_cost,
            billed_cost=usage.billed_cost,
        )


_INSERT_USAGE_RECORD = """
    INSERT INTO usage_records (
        session_key, agent_id, channel_type, tool_name, skill,
        model, provider, input_tokens, output_tokens,
        cache_read_tokens, cache_write_tokens, cost_usd, billed_cost_usd,
        created_at
    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

_DAY_SLOT_MS = 15 * 60 * 1000
"""Rows are summed per quarter hour before they are assigned to a local day.

Every UTC offset in the tz database is a whole number of quarter hours, and
so is every DST transition, so a quarter-hour slot never straddles a local
midnight: the per-day split is exact in any zone while SQLite still does the
summing."""

_UTC_DAY_MS = 86_400_000

_LEDGER_SLACK_USD = 1e-6
"""How far a day's ledger spend may be above its rows before it means a lost call.

Both add up the same per-call costs, so only float rounding is allowed for."""

MAX_DAILY_RANGE_DAYS = 400
"""Longest date range :py:meth:`UsageTracker.daily_usage` answers for."""

DEFAULT_USAGE_COST_LIMIT = 500
"""Rows ``usage.cost`` returns when the caller names no ``limit``."""

MAX_USAGE_COST_LIMIT = 5000
"""Largest ``limit`` ``usage.cost`` accepts."""


class UsageCostPage(NamedTuple):
    """One capped page of grouped usage rows (see ``query_usage_page``)."""

    rows: list[dict[str, Any]]
    truncated: bool
    total_cost_usd: float


_EFFECTIVE_COST_SQL = "CASE WHEN billed_cost_usd > 0 THEN billed_cost_usd ELSE cost_usd END"


_CREATE_USAGE_RECORDS = """
    CREATE TABLE IF NOT EXISTS usage_records (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        session_key TEXT NOT NULL,
        agent_id TEXT,
        channel_type TEXT,
        tool_name TEXT,
        skill TEXT,
        model TEXT NOT NULL,
        provider TEXT NOT NULL,
        input_tokens INTEGER NOT NULL DEFAULT 0,
        output_tokens INTEGER NOT NULL DEFAULT 0,
        cache_read_tokens INTEGER NOT NULL DEFAULT 0,
        cache_write_tokens INTEGER NOT NULL DEFAULT 0,
        cost_usd REAL NOT NULL DEFAULT 0.0,
        billed_cost_usd REAL NOT NULL DEFAULT 0.0,
        created_at INTEGER NOT NULL
    )
"""


_CREATE_MISSED_USAGE_RECORDS = """
    CREATE TABLE IF NOT EXISTS missed_usage_records (slot INTEGER PRIMARY KEY)
"""
"""The quarter hours (``created_at / _DAY_SLOT_MS``) with a call whose row was lost."""


_PRUNE_USAGE_RECORDS = (
    "DELETE FROM usage_records WHERE id IN "
    "(SELECT id FROM usage_records WHERE created_at < ? ORDER BY created_at LIMIT ?)"
)


def _ensure_usage_records(conn: sqlite3.Connection) -> None:
    """Create the ``usage_records`` table, its index and the table of missed ones if missing."""
    with conn:
        conn.execute(_CREATE_USAGE_RECORDS)
        conn.execute(_CREATE_MISSED_USAGE_RECORDS)
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_usage_records_created_at ON usage_records (created_at)"
        )


def _saved_missed_slots(conn: sqlite3.Connection, low_ms: int, high_ms: int) -> list[int]:
    """The quarter hours in ``low_ms``..``high_ms`` (exclusive) the file has lost rows for."""
    # Absent from a file that could not be written when the gateway started.
    if not conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name = 'missed_usage_records'"
    ).fetchone():
        return []
    return [
        slot
        for (slot,) in conn.execute(
            "SELECT slot FROM missed_usage_records WHERE slot >= ? AND slot < ?",
            (low_ms // _DAY_SLOT_MS, high_ms // _DAY_SLOT_MS),
        )
    ]


def _create_usage_records(path: str) -> None:
    """Open ``path`` (creating the file) and give it the ``usage_records`` schema."""
    conn = sqlite3.connect(path)
    try:
        _ensure_usage_records(conn)
    finally:
        conn.close()


_CORRUPT_SQLITE_CODES = frozenset({sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB})
_CORRUPT_SQLITE_MESSAGES = ("file is not a database", "database disk image is malformed")
_DB_SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal")


def _is_corrupt_db_error(exc: BaseException) -> bool:
    """True when SQLite itself says the file's content is not a usable database.

    That is ``SQLITE_NOTADB`` ("file is not a database") and ``SQLITE_CORRUPT``
    ("database disk image is malformed"). A locked or busy file, a missing
    table, a read-only or unopenable file, a full disk and an I/O error are
    all something else: the file may be perfectly good, so it is never moved.
    """
    if not isinstance(exc, sqlite3.DatabaseError):
        return False
    code = getattr(exc, "sqlite_errorcode", None)
    if isinstance(code, int):
        # The low byte is the primary code of an extended one (CORRUPT_INDEX...).
        return (code & 0xFF) in _CORRUPT_SQLITE_CODES
    text = str(exc).lower()
    return any(message in text for message in _CORRUPT_SQLITE_MESSAGES)


def _move_db_aside(path: str) -> str:
    """Rename ``path`` and its ``-wal``/``-shm``/``-journal`` files; return the new name.

    The name is ``<path>.corrupt-<UTC time>``: it sits beside the original,
    does not end in ``.db`` (the upgrade check reads every ``*.db`` under the
    state directory as a live database) and has no ``:`` in it. Nothing is
    deleted or overwritten. Either everything moves or, when one rename
    fails, what already moved is put back and the error raised: a new
    database started beside the old one's journal could replay it.
    """
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    target = f"{path}.corrupt-{stamp}"
    serial = 1
    while any(os.path.lexists(target + suffix) for suffix in ("", *_DB_SIDECAR_SUFFIXES)):
        serial += 1
        target = f"{path}.corrupt-{stamp}-{serial}"
    moved: list[tuple[str, str]] = []
    try:
        for suffix in ("", *_DB_SIDECAR_SUFFIXES):
            source = path + suffix
            if suffix and not os.path.lexists(source):
                continue
            os.rename(source, target + suffix)
            moved.append((source, target + suffix))
    except OSError:
        for source, dest in reversed(moved):
            with suppress(OSError):
                os.rename(dest, source)
        raise
    return target


class _CorruptDbRecovery:
    """Moves a corrupt ``usage_records`` file aside and starts a new one.

    Shared by the writer thread and the readers of one file. A caller notes
    ``generation`` before it opens its connection, closes that connection
    when a statement fails (an open handle blocks the rename on Windows) and
    then calls :py:meth:`recover`. True means a new file is in place and the
    statement is worth one more try.

    Two callers that meet the same corruption move the file once: the second
    finds ``generation`` changed and only retries. A rename that fails leaves
    the file where it is and is reported once. Moves, failed or not, are
    capped per process, so a disk that corrupts every new file, or a file
    that cannot be renamed, ends in the plain per-call error instead of a
    move on every batch.
    """

    _MAX_MOVES = 3

    def __init__(self, path: str, create: Callable[[str], None] = _create_usage_records) -> None:
        self._path = path
        self._create = create
        self._lock = threading.Lock()
        self._moves = 0
        self._move_failure_logged = False
        self.generation = 0

    def recover(self, exc: BaseException, generation: int) -> bool:
        if not _is_corrupt_db_error(exc):
            return False
        moved_to: str | None = None
        move_error: OSError | None = None
        create_error: Exception | None = None
        with self._lock:
            if self.generation != generation:
                return True  # moved by another caller since this one opened the file
            if self._moves >= self._MAX_MOVES:
                return False
            self._moves += 1
            try:
                moved_to = _move_db_aside(self._path)
            except OSError as e:
                if not self._move_failure_logged:
                    self._move_failure_logged = True
                    move_error = e
            else:
                self.generation += 1
                try:
                    self._create(self._path)
                except Exception as e:  # noqa: BLE001 - the retry reports it
                    create_error = e
        # Logged outside the lock, like the writer's own warnings.
        if moved_to is None:
            if move_error is not None:
                log.warning(
                    "usage_tracker.corrupt_db_move_failed",
                    path=self._path,
                    error=str(exc),
                    move_error=str(move_error),
                )
            return False
        log.warning(
            "usage_tracker.corrupt_db_moved_aside",
            path=self._path,
            moved_to=moved_to,
            error=str(exc),
        )
        if create_error is not None:
            log.warning("usage_tracker.db_init_failed", error=str(create_error))
        return True


class _UsageRecordWriter:
    """Appends ``usage_records`` rows on one background thread.

    A row is queued from the turn hot path and written later, so a turn never
    waits on SQLite: a slow disk, a locked file or a full disk costs the
    history a row (logged), never the turn its time. Rows queued close
    together are written in one transaction. The queue holds at most
    ``_MAX_QUEUED`` rows; past that the oldest is dropped (logged at most once
    a minute) so a stuck disk cannot grow memory without limit. A batch that
    finds the file corrupt has it moved aside (:py:class:`_CorruptDbRecovery`)
    and is then written to the new file.

    A lost row leaves its quarter hour behind, so its day is not read as a day
    without calls. What lost the row mostly also keeps that from being written,
    so it is held in memory (:py:meth:`missed_slots`) and tried again after
    each batch, while idle and at close. A process that ends before the file
    can be written loses it.

    With ``retention_days`` set, rows older than that are deleted on the same
    thread, after a batch and at most every ``_PRUNE_INTERVAL_S``: a few
    thousand per transaction, so a reader or a budget write is never held up.
    """

    _BATCH = 500
    _PRUNE_BATCH = 5_000
    _PRUNE_INTERVAL_S = 6 * 3600.0
    _IDLE_EXIT_S = 30.0
    _MAX_QUEUED = 10_000
    _DROP_LOG_INTERVAL_S = 60.0

    def __init__(
        self,
        path: str,
        recovery: _CorruptDbRecovery | None = None,
        *,
        retention_days: int = 0,
    ) -> None:
        self._path = path
        self._retention_days = retention_days
        self._pruned_at: float | None = None
        self._recovery = recovery if recovery is not None else _CorruptDbRecovery(path)
        self._lock = threading.Lock()
        self._changed = threading.Condition(self._lock)
        self._rows: deque[tuple[Any, ...]] = deque()
        self._writing = 0
        self._thread: threading.Thread | None = None
        self._closed = False
        self._dropped = 0
        self._drop_logged_at: float | None = None
        self._missed: set[int] = set()

    def _note_missed(self, rows: Iterable[tuple[Any, ...]]) -> None:
        """Remember when the lost ``rows`` were made. Call it with the lock held."""
        self._missed.update(row[-1] // _DAY_SLOT_MS for row in rows)

    def missed_slots(self) -> set[int]:
        """The quarter hours with lost rows that are not in the file yet."""
        with self._lock:
            return set(self._missed)

    def _save_missed(self) -> None:
        """Write the quarter hours with lost rows to the file; kept for later if it fails."""
        slots = self.missed_slots()
        if not slots:
            return
        try:
            conn = sqlite3.connect(self._path, timeout=1.0)
            try:
                with conn:
                    conn.execute(_CREATE_MISSED_USAGE_RECORDS)
                    conn.executemany(
                        "INSERT OR IGNORE INTO missed_usage_records (slot) VALUES (?)",
                        [(slot,) for slot in slots],
                    )
            finally:
                conn.close()
        except Exception as e:  # noqa: BLE001 - the lost rows were logged; tried again
            log.debug("usage_tracker.save_missed_failed", error=str(e))
            return
        with self._lock:
            self._missed -= slots

    def submit(self, row: tuple[Any, ...]) -> None:
        dropped = 0
        try:
            with self._lock:
                if self._closed:
                    self._note_missed([row])
                    return
                if len(self._rows) >= self._MAX_QUEUED:
                    self._note_missed([self._rows.popleft()])
                    self._dropped += 1
                    now = time.monotonic()
                    if (
                        self._drop_logged_at is None
                        or now - self._drop_logged_at >= self._DROP_LOG_INTERVAL_S
                    ):
                        self._drop_logged_at = now
                        dropped = self._dropped
                self._rows.append(row)
                if self._thread is None:
                    try:
                        self._start_thread()
                    except BaseException:
                        # Nothing will write this row: take it back so the next
                        # call starts a thread again and ``flush`` is not stuck.
                        self._note_missed([self._rows.pop()])
                        raise
                self._changed.notify_all()
        finally:
            # Logged after the lock is released: a slow log handler must not
            # stall the turns queueing rows or the writer taking them.
            if dropped:
                log.warning("usage_tracker.usage_record_queue_full", dropped=dropped)

    def _start_thread(self) -> None:
        """Start the writer thread. Call it with the lock held."""
        thread = threading.Thread(target=self._run, name="usage-records-writer", daemon=True)
        thread.start()
        self._thread = thread

    def flush(self, timeout: float = 5.0) -> bool:
        """Wait until every queued row is written (or dropped). True when idle."""
        with self._changed:
            return self._changed.wait_for(lambda: not self._rows and not self._writing, timeout)

    def close(self, timeout: float = 5.0) -> bool:
        """Write what is queued, then stop the thread. Later rows are dropped.

        Waits at most ``timeout`` seconds; rows still unwritten then are
        logged and lost with the daemon thread. True when everything was
        written.
        """
        with self._lock:
            self._closed = True
            if self._thread is None and self._missed:
                with suppress(RuntimeError):  # no thread to be had: nothing to write with
                    self._start_thread()
            thread = self._thread
            self._changed.notify_all()
        if thread is not None:
            thread.join(timeout)
        with self._lock:
            left = len(self._rows) + self._writing
        if left:
            log.warning("usage_tracker.close_left_rows_unwritten", rows=left)
        return left == 0

    def _run(self) -> None:
        try:
            while True:
                try:
                    self._work()
                    return
                except BaseException as e:
                    # ``_work`` catches ``Exception`` where it writes; anything past that,
                    # or a log line that fails, ends the thread and the next row starts a
                    # new one. Not while rows wait: no row may come, and ``flush`` and
                    # ``close`` would wait for these in vain. Each round takes a batch off
                    # the queue first, so this comes to an end.
                    with self._lock:
                        if not self._rows:
                            self._thread = None
                            raise
                    # Most likely to fail again: what failed may have been the log.
                    with suppress(BaseException):
                        log.warning("usage_tracker.usage_record_writer_interrupted", error=repr(e))
        finally:
            # However it ends, the next row finds no thread. Unless it has started one.
            with self._lock:
                if self._thread is threading.current_thread():
                    self._thread = None

    def _work(self) -> None:
        """Write what is queued, batch by batch, until idle or closed."""
        while True:
            with self._changed:
                if not self._rows and not self._closed:
                    self._changed.wait(self._IDLE_EXIT_S)
                closing = self._closed and not self._rows
                if not self._rows and not self._missed:
                    # ``submit`` queues under this lock, so nothing is on
                    # its way: the next row starts a fresh thread.
                    self._thread = None
                    return
                batch = [self._rows.popleft() for _ in range(min(self._BATCH, len(self._rows)))]
                self._writing = len(batch)
            if batch:
                try:
                    self._write(batch)
                except BaseException:
                    with self._changed:
                        self._note_missed(batch)
                    raise
                finally:
                    with self._changed:
                        self._writing = 0
                        self._changed.notify_all()
            self._save_missed()
            if batch:
                self._prune_if_due()
            if closing:
                with self._lock:
                    self._thread = None
                return

    def _prune_if_due(self) -> None:
        """Delete the rows past the retention, when it is set and the last pass is old enough."""
        now = time.monotonic()
        if self._retention_days <= 0 or (
            self._pruned_at is not None and now - self._pruned_at < self._PRUNE_INTERVAL_S
        ):
            return
        self._pruned_at = now
        cutoff_ms = int((time.time() - self._retention_days * 86_400) * 1000)
        deleted = 0
        try:
            conn = sqlite3.connect(self._path, timeout=5.0)
            try:
                while True:
                    with conn:
                        count = conn.execute(_PRUNE_USAGE_RECORDS, (cutoff_ms, self._PRUNE_BATCH))
                    deleted += count.rowcount
                    # What is left when the gateway stops goes with a later pass.
                    if count.rowcount < self._PRUNE_BATCH or self._closed:
                        break
                with conn:
                    conn.execute(_CREATE_MISSED_USAGE_RECORDS)
                    conn.execute(
                        "DELETE FROM missed_usage_records WHERE slot < ?",
                        (cutoff_ms // _DAY_SLOT_MS,),
                    )
            finally:
                conn.close()
        except Exception as e:  # noqa: BLE001 - tried again after the interval
            log.warning("usage_tracker.prune_failed", error=str(e))
        if deleted:
            log.info("usage_tracker.pruned", rows=deleted, retention_days=self._retention_days)

    def _write(self, batch: list[tuple[Any, ...]]) -> None:
        generation = self._recovery.generation
        error = self._insert(batch)
        if error is not None and self._recovery.recover(error, generation):
            # The corrupt file was moved aside: this batch goes to the new one.
            error = self._insert(batch)
        if error is not None:
            with self._lock:
                self._note_missed(batch)
            log.warning(
                "usage_tracker.insert_usage_record_failed", error=str(error), rows=len(batch)
            )

    def _insert(self, batch: list[tuple[Any, ...]]) -> Exception | None:
        """Write ``batch`` in one transaction; the error, with the file closed, if not."""
        try:
            conn = sqlite3.connect(self._path, timeout=0.0)
        except Exception as e:
            return e
        try:
            # Changes a new file once. SQLite refuses that at once while another write is
            # under way, whatever the timeout, so it is only tried: the rows are written
            # without WAL then, and the next batch tries again.
            with suppress(sqlite3.OperationalError):
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=5000")
            with conn:
                conn.executemany(_INSERT_USAGE_RECORD, batch)
        except Exception as e:
            return e
        finally:
            conn.close()
        return None


def _local_day_bounds_ms(start: date, end: date, tz: tzinfo) -> tuple[int, int]:
    """``[start 00:00, end + 1 day 00:00)`` in ``tz``, as epoch milliseconds."""
    low = datetime.combine(start, datetime.min.time(), tzinfo=tz)
    high = datetime.combine(end + timedelta(days=1), datetime.min.time(), tzinfo=tz)
    return int(low.timestamp() * 1000), int(high.timestamp() * 1000)


def _usage_sums(row: tuple[Any, ...]) -> dict[str, Any]:
    """The token and cost columns shared by every ``daily_usage`` aggregate."""
    input_tokens, output_tokens, cache_read, cache_write, cost, calls = row
    return {
        "inputTokens": int(input_tokens or 0),
        "outputTokens": int(output_tokens or 0),
        "cacheReadTokens": int(cache_read or 0),
        "cacheWriteTokens": int(cache_write or 0),
        "totalTokens": int(input_tokens or 0) + int(output_tokens or 0),
        "costUsd": round(float(cost or 0.0), 6),
        "modelCalls": int(calls or 0),
    }


_SUM_COLUMNS = (
    "SUM(input_tokens), SUM(output_tokens), SUM(cache_read_tokens), "
    f"SUM(cache_write_tokens), SUM({_EFFECTIVE_COST_SQL}), COUNT(*)"
)


UNATTRIBUTED_AGENT_ID = ""
"""The ``agentId`` that ``daily_usage`` reports for usage recorded with no agent id."""

_AGENT_KEY_SQL = f"COALESCE(NULLIF(TRIM(agent_id), ''), '{UNATTRIBUTED_AGENT_ID}')"
"""One group key for a missing, empty or blank ``agent_id``."""


class _CorruptUsageDbError(sqlite3.DatabaseError):
    """Damage the init probe found without SQLite raising it itself.

    Carries ``SQLITE_CORRUPT`` so :py:func:`_is_corrupt_db_error` classifies
    it like SQLite's own report and :py:class:`_CorruptDbRecovery` moves
    the file aside through the same capped, logged path as a write/read
    that meets the corruption first.
    """

    def __init__(self, detail: str) -> None:
        super().__init__(detail)
        self.sqlite_errorcode = sqlite3.SQLITE_CORRUPT


_QUICK_CHECK_ERROR_CODE = re.compile(r"error code[= ](\d+)")
_QUICK_CHECK_IO_MESSAGES = ("i/o error", "unable to get the page")


def _quick_check_detail_is_io_error(detail: str) -> bool:
    """True when a non-``ok`` ``quick_check`` row reports I/O trouble, not damage.

    ``quick_check`` reports as rows what a statement would raise, so an
    unreadable disk arrives as text -- "disk I/O error", or "Page 35:
    unable to get the page. error code=266" (``SQLITE_IOERR_READ``; the
    low byte of an extended code is the primary one). That is not
    corruption: the file may be perfectly good once the disk answers
    again, so it must not be moved aside. A corruption code in the same
    wording ("... unable to get the page. error code=11") still counts
    as corruption, as does every structural report with no I/O sign.
    """
    codes = [int(code) for code in _QUICK_CHECK_ERROR_CODE.findall(detail)]
    if any((code & 0xFF) in _CORRUPT_SQLITE_CODES for code in codes):
        return False
    if any((code & 0xFF) == sqlite3.SQLITE_IOERR for code in codes):
        return True
    text = detail.lower()
    return any(message in text for message in _QUICK_CHECK_IO_MESSAGES)


# A WAL header is 32 bytes, a rollback-journal header 28; recovery needs
# at least one frame/page past it. The magics are SQLite's own: without
# them SQLite itself will not replay or roll back anything.
_RECOVERABLE_SIDECARS = (
    ("-wal", (b"\x37\x7f\x06\x82", b"\x37\x7f\x06\x83"), 32),
    ("-journal", (bytes.fromhex("d9d505f920a163d7"),), 28),
)


def _has_recoverable_sidecar(path: str) -> bool:
    """True when a ``-wal``/hot ``-journal`` beside ``path`` may still recover it.

    A torn main file -- header included -- is exactly what WAL replay and
    hot-journal rollback exist to undo, but only when the sidecar is one
    SQLite would act on: right magic, with frames/pages past its header.
    Anything else (a stale or foreign sidecar) recovers nothing, and
    opening the file would make SQLite discard it before the move aside
    could preserve it, so the header probe still runs for those.
    """
    for suffix, magics, header_size in _RECOVERABLE_SIDECARS:
        try:
            with open(path + suffix, "rb") as handle:
                head = handle.read(8)
                size = handle.seek(0, os.SEEK_END)
        except OSError:
            continue
        if size > header_size and head.startswith(magics):
            return True
    return False


_global_usage_tracker: UsageTracker | None = None


class UsageTracker:
    """Tracks per-session token usage and cost."""

    def __init__(
        self,
        default_provider_id: str = "",
        db_path: str | None = None,
        *,
        ledger_db_path: str | None = None,
        retention_days: int = 0,
    ) -> None:
        """
        ``db_path`` backs the detailed ``usage_records`` history: one
        timestamped row per billed model call, which is what per-day figures
        are summed from. Rows are written on a background thread
        (:py:class:`_UsageRecordWriter`), never on the turn's event loop.
        ``retention_days`` is how long they are kept; ``0`` keeps them for good.

        ``ledger_db_path`` backs the spend ledger that budget ceilings read.
        It is deliberately a *separate* file from the session database: the
        ledger is written synchronously from the turn hot path, and sharing a
        file with the session store's async writer would make every ledger
        commit contend for that write lock on the event loop. The tracker owns
        this file's schema outright, so it is also not a second schema owner
        inside a migration-managed database.
        """
        global _global_usage_tracker
        # Cache-shaped, not session-shaped: ``rpc_usage._append_tracker_only_rows``
        # reads these to give a session its per-model breakdown, which disk
        # persistence does not record, so dropping a session the moment it ends
        # is the regression that helper exists to prevent. A TTL keeps a
        # recently-ended session reportable and still bounds the map.
        self._sessions: BoundedRegistry[str, SessionUsage] = BoundedRegistry(
            shape="cache",
            name="UsageTracker._sessions",
        )
        self._scopes: BoundedRegistry[tuple[str, str], SessionUsage] = BoundedRegistry(
            name="UsageTracker._scopes",
            session_of=lambda key, _value: key[0],
        )
        self._default_provider_id = str(default_provider_id or "").strip().lower()
        self._db_path = db_path
        self._ledger_db_path = ledger_db_path
        self._session_metadata: BoundedRegistry[str, tuple[str, str]] = BoundedRegistry(
            name="UsageTracker._session_metadata",
            session_of=lambda key, _value: key,
        )
        self._warned_keys: set[str] = set()
        # In-process mirror of the persisted ledger. Reads take the larger of
        # the two: a dropped write (sqlite busy, disk full) must not be able to
        # under-report spend and silently retire a ceiling.
        self._daily_spend: dict[tuple[str, str, str], float] = {}
        self._daily_spend_day = ""
        # Session-shaped: both describe a session while it is live. An ended
        # session cannot accrue more spend, so its ceiling is moot and the
        # terminal event is the right moment to drop the mirror; the in-memory
        # copy guards a dropped ledger write only for as long as the session can
        # still spend.
        self._session_spend: BoundedRegistry[str, float] = BoundedRegistry(
            shape="session",
            name="UsageTracker._session_spend",
            session_of=lambda key, _value: key,
        )
        self._session_active_skill: BoundedRegistry[str, str] = BoundedRegistry(
            shape="session",
            name="UsageTracker._session_active_skill",
            session_of=lambda key, _value: key,
        )
        # Headroom held for turns that have been admitted but have not yet
        # recorded their spend. Without it every member of a concurrent
        # fan-out reads the same pre-fan-out snapshot and clears the same
        # ceiling. Keyed by ledger scope, mirroring the spend it stands in for.
        self._pending_spend: dict[tuple[str, str], float] = {}
        self._reservations: dict[str, tuple[float, tuple[tuple[str, str], ...]]] = {}
        self._records: _UsageRecordWriter | None = None
        self._records_recovery: _CorruptDbRecovery | None = None
        _global_usage_tracker = self

        if self._db_path:
            self._records_recovery = _CorruptDbRecovery(self._db_path)
            self._init_db()
            self._records = _UsageRecordWriter(
                self._db_path, self._records_recovery, retention_days=retention_days
            )
        if self._ledger_db_path:
            self._init_ledger_db()

    def _connect(self, path: str) -> sqlite3.Connection:
        """Open a short-lived connection tuned for hot-path writes.

        WAL keeps readers off the write lock and ``synchronous=NORMAL`` drops
        the per-commit fsync, so a ledger write costs well under a
        millisecond. ``busy_timeout`` is deliberately short: this runs on the
        event loop, and blocking every session for seconds to record a cost
        row is worse than dropping the row (the in-process mirror covers it).
        """
        conn = sqlite3.connect(path, timeout=0.25)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=250")
        except Exception as e:  # noqa: BLE001 - pragmas are best-effort
            log.warning("usage_tracker.pragma_failed", error=str(e))
        return conn

    def _init_ledger_db(self) -> None:
        if not self._ledger_db_path:
            return
        conn = self._connect(self._ledger_db_path)
        try:
            with conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS spend_ledger (
                        day TEXT,
                        scope_kind TEXT,
                        scope_id TEXT,
                        cost_usd REAL NOT NULL DEFAULT 0.0,
                        PRIMARY KEY (day, scope_kind, scope_id)
                    )
                    """
                )
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS session_spend (
                        session_key TEXT PRIMARY KEY,
                        cost_usd REAL NOT NULL DEFAULT 0.0
                    )
                    """
                )
        except Exception as e:
            log.warning("usage_tracker.ledger_init_failed", error=str(e))
        finally:
            conn.close()

    def _init_db(self) -> None:
        """Probe the history file at init; move it aside if it is corrupt.

        #4597 made the writer and readers recover when they meet a corrupt
        file, but init only ensured the schema: opening a non-database
        makes SQLite discard its ``-wal``/``-shm`` sidecars before any
        move, and interior damage (a truncated file, a damaged page) that
        ``CREATE TABLE IF NOT EXISTS`` never touches went unnoticed until
        a later read or write. The probe checks the header before SQLite
        opens the file -- unless a WAL or hot journal beside it could
        still recover a torn main file, header included, in which case
        SQLite opens (and recovers) first -- and ``quick_check``s the
        interior, then hands any corruption to the shared
        :py:class:`_CorruptDbRecovery`: same capped moves, same
        ``corrupt_db_moved_aside`` warning, sidecars preserved. Anything
        else (locked, unopenable, a ``quick_check`` I/O error) is reported
        as before and the file left exactly where it is.
        """
        if not self._db_path:
            return
        recovery = self._records_recovery
        generation = recovery.generation if recovery is not None else 0
        try:
            self._probe_and_create_db()
        except Exception as e:
            if recovery is None or not recovery.recover(e, generation):
                log.warning("usage_tracker.db_init_failed", error=str(e))

    def _probe_and_create_db(self) -> None:
        """``quick_check`` the history file, then ensure its schema exists.

        ``quick_check(1)`` stops at the first sign of damage; a garbage or
        truncated file raises a corruption-class ``DatabaseError`` instead.
        The connection is closed on every path so the caller can rename the
        file (Windows will not rename an open one).

        The header is checked before SQLite opens the file at all: opening
        a non-database makes SQLite discard its ``-wal``/``-shm`` sidecars,
        and quarantining is supposed to preserve every byte. The one
        exception is a sidecar SQLite could still recover from
        (:py:func:`_has_recoverable_sidecar`): a torn header is what WAL
        replay and hot-journal rollback undo, so those get to run first
        and only a file still corrupt after recovery is moved aside.
        """
        if not self._db_path:
            return
        try:
            with open(self._db_path, "rb") as handle:
                header = handle.read(16)
        except FileNotFoundError:
            header = b""
        if (
            header
            and header != b"SQLite format 3\x00"
            and not _has_recoverable_sidecar(self._db_path)
        ):
            raise _CorruptUsageDbError("file is not a database (bad header)")
        conn = sqlite3.connect(self._db_path)
        try:
            rows = conn.execute("PRAGMA quick_check(1)").fetchall()
            if rows != [("ok",)]:
                detail = str(rows[0][0]) if rows else "quick_check returned no result"
                if _quick_check_detail_is_io_error(detail):
                    # Not corruption: the disk, not the file, failed the
                    # check. Raised as a plain operational error so the
                    # caller logs it and leaves the file where it is.
                    raise sqlite3.OperationalError(detail)
                raise _CorruptUsageDbError(detail)
            _ensure_usage_records(conn)
        finally:
            conn.close()

    def _read_records[T](self, read: Callable[[sqlite3.Connection], T]) -> T:
        """Run ``read`` on a connection to the history file, then close it.

        When SQLite reports the file corrupt it is moved aside and ``read``
        runs once more on the new, empty file, so the caller answers as it
        would for a history that has just begun. Any other error, and a
        corrupt file that could not be moved, is raised.
        """
        recovery = self._records_recovery
        generation = recovery.generation if recovery is not None else 0
        try:
            return self._read_once(read)
        except sqlite3.DatabaseError as e:
            if recovery is None or not recovery.recover(e, generation):
                raise
        return self._read_once(read)

    def _read_once[T](self, read: Callable[[sqlite3.Connection], T]) -> T:
        assert self._db_path is not None
        conn = sqlite3.connect(self._db_path)
        try:
            return read(conn)
        finally:
            conn.close()

    def _bump_daily_mirror(
        self, day: str, scope_kind: str, scope_id: str, incremental_cost: float
    ) -> None:
        """Accumulate one scope's spend in the in-process ledger mirror."""
        if incremental_cost <= 0.0:
            return
        if day != self._daily_spend_day:
            # Day rolled over. Yesterday's mirror can never be read again
            # (every lookup is keyed by the current UTC day), so drop it
            # rather than let a long-lived gateway accumulate one entry per
            # scope per day forever. The warn-once bookkeeping is dropped with
            # it: daily keys are dead, and a session that spans midnight is
            # worth re-warning about once on the new day.
            self._daily_spend.clear()
            self._warned_keys.clear()
            self._daily_spend_day = day
        ledger_key = (day, scope_kind, scope_id)
        self._daily_spend[ledger_key] = self._daily_spend.get(ledger_key, 0.0) + incremental_cost

    def get_spend(self, day: str, scope_kind: str, scope_id: str) -> float:
        """Return accumulated spend for one ledger scope on one UTC day.

        The persisted row and the in-process mirror are reconciled by taking
        the larger of the two. They diverge only when a write was dropped, and
        in that direction the persisted row under-reports — which would retire
        a ceiling rather than enforce it.
        """
        mirror = self._daily_spend.get((day, scope_kind, scope_id), 0.0)
        if not self._ledger_db_path:
            return mirror
        conn = self._connect(self._ledger_db_path)
        try:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT cost_usd FROM spend_ledger "
                "WHERE day = ? AND scope_kind = ? AND scope_id = ?",
                (day, scope_kind, scope_id),
            )
            row = cursor.fetchone()
            return max(mirror, float(row[0])) if row else mirror
        except Exception as e:
            log.warning("usage_tracker.ledger_query_failed", error=str(e))
            return mirror
        finally:
            conn.close()

    def get_session_db_cost(self, session_key: str) -> float:
        """Return the persisted lifetime cost recorded for one session."""
        if not self._ledger_db_path:
            return 0.0
        conn = self._connect(self._ledger_db_path)
        try:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT cost_usd FROM session_spend WHERE session_key = ?",
                (session_key,),
            )
            row = cursor.fetchone()
            return float(row[0]) if row else 0.0
        except Exception as e:
            log.warning("usage_tracker.session_spend_query_failed", error=str(e))
            return 0.0
        finally:
            conn.close()

    def get_effective_session_cost(self, session_key: str) -> float:
        """Best known lifetime cost for a session.

        The in-process total covers only what this process has seen. After a
        restart a resumed session starts from zero in memory while the ledger
        still holds what it spent before, so a session ceiling must compare
        against the larger of the two — otherwise a crash-and-respawn hands
        the session a fresh allowance.
        """
        persisted = self._session_spend.get(session_key)
        if persisted is None:
            persisted = self.get_session_db_cost(session_key)
        mem_usage = self._sessions.get(session_key)
        in_memory = mem_usage.total_cost if mem_usage is not None else 0.0
        return max(in_memory, persisted)

    def get_session_scope(self, session_key: str) -> tuple[str, str]:
        meta = self._session_metadata.get(session_key)
        if meta is None:
            meta = parse_session_key_scope(session_key)
            self._session_metadata[session_key] = meta
        return meta

    def check_budget_limits(self, session_key: str, config: Any) -> tuple[bool, str | None]:
        """Evaluate every configured spend ceiling for ``session_key``.

        Returns ``(hard_stop, message)``. ``hard_stop`` True means the caller
        must refuse the work; ``message`` carries operator-facing text for
        either that refusal or — with ``hard_stop`` False — a one-shot warning.

        Hard stops are evaluated across all scopes before warnings, so a
        breached ceiling is never masked by a warning from an earlier scope.
        Warnings fire at most once per scope per day/session so a long-running
        session does not repeat the same alert on every turn.

        This weighs recorded spend only. Turn *admission* goes through
        :py:meth:`reserve_turn_budget`, which also counts headroom held by
        turns already in flight; the re-check between iterations inside a turn
        stays on this method so a turn is never stopped by its own reservation.
        """
        checks = self._budget_checks(session_key, config)
        breach = self._first_breached_ceiling(session_key, checks, count_pending=False)
        if breach is not None:
            return True, breach
        return False, self._first_warning(session_key, checks)

    def reserve_turn_budget(
        self,
        session_key: str,
        config: Any,
        *,
        estimate: float | None = None,
    ) -> tuple[bool, str | None, str | None]:
        """Admit one turn against the ceilings and hold headroom for it.

        Spend only lands in the ledger via :py:meth:`add` *while* a turn burns
        tokens, so a plain check-then-act gate lets every member of a
        concurrent subagent fan-out read the same pre-fan-out snapshot and
        clear the same ceiling — overshoot then scales with fan-out width
        rather than with one turn's cost. Admission therefore reserves an
        estimate of one turn's cost against every scope the session bills to,
        and each sibling admitted afterwards sees that reservation.

        The check and the reservation happen inside this one synchronous call,
        so no ``await`` can interleave between them and no sibling can be
        admitted against a snapshot that predates an already-admitted turn.

        Returns ``(hard_stop, message, reservation_id)``. ``reservation_id`` is
        None when nothing was held — a refused turn, budgets switched off, no
        ceiling configured, or a zero estimate. When it is not None the caller
        **must** hand it to :py:meth:`release_turn_budget` on every exit path,
        including error and cancellation, or the headroom is held forever.
        """
        checks = self._budget_checks(session_key, config)
        if not checks:
            # No ceiling is configured, so there is nothing for a reservation
            # to protect and no reason to pay for the bookkeeping.
            return False, None, None
        breach = self._first_breached_ceiling(session_key, checks, count_pending=True)
        if breach is not None:
            return True, breach, None
        message = self._first_warning(session_key, checks)
        amount = self._reservation_estimate(config) if estimate is None else float(estimate)
        return False, message, self._hold_reservation(session_key, amount)

    def release_turn_budget(self, reservation_id: str | None) -> None:
        """Free headroom held by :py:meth:`reserve_turn_budget`.

        Idempotent and total: None, an unknown id, or a second release are all
        no-ops rather than errors, so a caller's ``finally`` never has to guard
        the call or track whether it already ran.
        """
        if not reservation_id:
            return
        held = self._reservations.pop(reservation_id, None)
        if held is None:
            return
        amount, pending_keys = held
        for key in pending_keys:
            remaining = self._pending_spend.get(key, 0.0) - amount
            if remaining > _PENDING_EPSILON:
                self._pending_spend[key] = remaining
            else:
                # Float subtraction leaves dust; dropping the key keeps the
                # map from growing one stale entry per scope forever.
                self._pending_spend.pop(key, None)

    def held_headroom(self, scope_kind: str, scope_id: str) -> float:
        """Return headroom currently reserved for in-flight turns on one scope."""
        return self._pending_spend.get((scope_kind, scope_id), 0.0)

    @staticmethod
    def _reservation_estimate(config: Any) -> float:
        """One turn's assumed cost, in dollars. Never negative."""
        raw = getattr(config, "turn_reservation", None)
        if raw is None:
            return DEFAULT_TURN_RESERVATION_USD
        try:
            return max(0.0, float(raw))
        except (TypeError, ValueError):
            return DEFAULT_TURN_RESERVATION_USD

    def _hold_reservation(self, session_key: str, amount: float) -> str | None:
        """Book ``amount`` against every ledger scope this session bills to."""
        if amount <= 0.0:
            return None
        agent_id, channel = self.get_session_scope(session_key)
        pending_keys = (
            ("session", session_key),
            ("gateway", "global"),
            ("agent", agent_id),
            ("channel", channel),
        )
        for key in pending_keys:
            self._pending_spend[key] = self._pending_spend.get(key, 0.0) + amount
        reservation_id = uuid.uuid4().hex
        self._reservations[reservation_id] = (amount, pending_keys)
        return reservation_id

    def _budget_checks(self, session_key: str, config: Any) -> list[_BudgetCheck]:
        """Build one entry per ceiling that ``config`` actually configures.

        Spend is only read for scopes that have a ceiling, so the default
        all-None config costs four ``getattr`` pairs and no SQLite queries.
        """
        if config is None or not getattr(config, "enabled", True):
            return []

        agent_id, channel = self.get_session_scope(session_key)
        day = datetime.now(UTC).strftime("%Y-%m-%d")
        checks: list[_BudgetCheck] = []

        session_limit = getattr(config, "session_limit", None)
        session_warn = getattr(config, "session_warn", None)
        if session_limit is not None or session_warn is not None:
            checks.append(
                _BudgetCheck(
                    scope="session",
                    label="Session cost",
                    warn_key=f"session:{session_key}",
                    pending_key=("session", session_key),
                    spend=self.get_effective_session_cost(session_key),
                    limit=session_limit,
                    warn=session_warn,
                )
            )

        daily_limit = getattr(config, "daily_limit", None)
        daily_warn = getattr(config, "daily_warn", None)
        if daily_limit is not None or daily_warn is not None:
            checks.append(
                _BudgetCheck(
                    scope="daily",
                    label="Daily gateway cost",
                    warn_key=f"daily:{day}",
                    pending_key=("gateway", "global"),
                    spend=self.get_spend(day, "gateway", "global"),
                    limit=daily_limit,
                    warn=daily_warn,
                )
            )

        agent_limit = _scope_ceiling(config, "agent_daily_limit", agent_id)
        agent_warn = _scope_ceiling(config, "agent_daily_warn", agent_id)
        if agent_limit is not None or agent_warn is not None:
            checks.append(
                _BudgetCheck(
                    scope="agent_daily",
                    label=f"Daily cost for agent '{agent_id}'",
                    warn_key=f"agent:{day}:{agent_id}",
                    pending_key=("agent", agent_id),
                    spend=self.get_spend(day, "agent", agent_id),
                    limit=agent_limit,
                    warn=agent_warn,
                )
            )

        channel_limit = _scope_ceiling(config, "channel_daily_limit", channel)
        channel_warn = _scope_ceiling(config, "channel_daily_warn", channel)
        if channel_limit is not None or channel_warn is not None:
            checks.append(
                _BudgetCheck(
                    scope="channel_daily",
                    label=f"Daily cost for channel '{channel}'",
                    warn_key=f"channel:{day}:{channel}",
                    pending_key=("channel", channel),
                    spend=self.get_spend(day, "channel", channel),
                    limit=channel_limit,
                    warn=channel_warn,
                )
            )

        return checks

    def _first_breached_ceiling(
        self,
        session_key: str,
        checks: list[_BudgetCheck],
        *,
        count_pending: bool,
    ) -> str | None:
        """Return the refusal message for the first breached hard limit."""
        for check in checks:
            if check.limit is None:
                continue
            held = self.held_headroom(*check.pending_key) if count_pending else 0.0
            if check.spend + held < check.limit:
                continue
            log.warning(
                "budget.limit_exceeded",
                scope=check.scope,
                session_key=session_key,
                spend=check.spend,
                reserved=held,
                limit=check.limit,
            )
            if held > 0.0:
                return (
                    f"{check.label} ${check.spend:,.4f} plus ${held:,.4f} reserved for turns "
                    f"already running has reached the ${check.limit:,.4f} budget limit."
                )
            return (
                f"{check.label} ${check.spend:,.4f} has reached "
                f"the ${check.limit:,.4f} budget limit."
            )
        return None

    def _first_warning(self, session_key: str, checks: list[_BudgetCheck]) -> str | None:
        """Return the first unsent warning message, weighed on recorded spend.

        Reservations are deliberately not counted here: a warning names a
        number an operator can go and look up in the ledger.
        """
        for check in checks:
            if check.warn is None or check.spend < check.warn:
                continue
            if check.warn_key in self._warned_keys:
                continue
            self._warned_keys.add(check.warn_key)
            log.warning(
                "budget.warning",
                scope=check.scope,
                session_key=session_key,
                spend=check.spend,
                threshold=check.warn,
            )
            return (
                f"{check.label} ${check.spend:,.4f} has reached "
                f"the ${check.warn:,.4f} budget warning threshold."
            )
        return None

    def add(
        self,
        session_key: str,
        input_tokens: int,
        output_tokens: int,
        model_id: str = "",
        *,
        cache_read_tokens: int = 0,
        cache_write_tokens: int = 0,
        billed_cost: float = 0.0,
        provider_id: str = "",
    ) -> None:
        """Record token usage for a session.

        ``billed_cost`` flows through to :py:attr:`ModelUsage.billed_cost` so
        the per-model breakdown can report real provider-billed figures
        instead of the cache-blind pricing-table estimate.
        """
        effective_provider_id = str(provider_id or self._default_provider_id).strip().lower()
        cost = _estimate_cost(
            model_id,
            effective_provider_id,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cache_read_tokens=cache_read_tokens,
            cache_write_tokens=cache_write_tokens,
        )
        usage = self._sessions.get(session_key)
        if usage is None:
            usage = SessionUsage(model_id=model_id, provider_id=effective_provider_id)
        usage.add(
            input_tokens,
            output_tokens,
            model_id=model_id,
            cache_read_tokens=cache_read_tokens,
            cache_write_tokens=cache_write_tokens,
            billed_cost=billed_cost,
            provider_id=effective_provider_id,
            estimated_cost=cost if model_id else None,
        )
        # Re-set on every write, not just the first: BoundedRegistry stamps the
        # TTL in `set()` only, so a session that never re-triggers this would
        # have its cache_ttl_seconds measured from the first turn, not the last
        # -- a continuously active session would lose its SessionUsage mid-run.
        self._sessions[session_key] = usage
        if model_id:
            usage.model_id = model_id
        scope_key = _current_usage_scope.get()
        if scope_key:
            scoped = self._scopes.get((session_key, scope_key))
            if scoped is None:
                scoped = SessionUsage(model_id=model_id, provider_id=effective_provider_id)
                self._scopes[(session_key, scope_key)] = scoped
            scoped.add(
                input_tokens,
                output_tokens,
                model_id=model_id,
                cache_read_tokens=cache_read_tokens,
                cache_write_tokens=cache_write_tokens,
                billed_cost=billed_cost,
                provider_id=effective_provider_id,
                estimated_cost=cost if model_id else None,
            )
            if model_id:
                scoped.model_id = model_id

        effective_cost = billed_cost if billed_cost > 0.0 else cost

        # Spend ledger — mirrored in memory with or without a DB so budget
        # ceilings apply to an in-memory tracker too.
        agent_id, channel = self.get_session_scope(session_key)
        day = datetime.now(UTC).strftime("%Y-%m-%d")
        ledger_scopes = (("gateway", "global"), ("agent", agent_id), ("channel", channel))
        if effective_cost > 0.0:
            for scope_kind, scope_id in ledger_scopes:
                self._bump_daily_mirror(day, scope_kind, scope_id, effective_cost)
            if session_key not in self._session_spend:
                # Seed from the ledger so a session resumed after a restart
                # keeps counting from what it already spent.
                self._session_spend[session_key] = self.get_session_db_cost(session_key)
            self._session_spend[session_key] += effective_cost
            self._persist_ledger(day, ledger_scopes, session_key, effective_cost)

        if self._records is None:
            return
        # Never let the history cost the turn: anything wrong here is logged
        # and the row dropped. The write itself happens on the writer thread.
        try:
            tool_name = _current_tool_name.get()
            scope_key = _current_usage_scope.get()
            if not tool_name and scope_key:
                tool_name = scope_key

            skill = _current_skill_name.get()
            if not skill:
                skill = self._session_active_skill.get(session_key)

            self._records.submit(
                (
                    session_key,
                    agent_id,
                    channel,
                    tool_name,
                    skill,
                    model_id,
                    effective_provider_id,
                    input_tokens,
                    output_tokens,
                    cache_read_tokens,
                    cache_write_tokens,
                    cost,
                    billed_cost,
                    int(time.time() * 1000),
                )
            )
        except Exception as e:
            log.warning("usage_tracker.queue_usage_record_failed", error=str(e))

    def flush_records(self, timeout: float = 5.0) -> bool:
        """Wait for queued ``usage_records`` rows to reach disk. True when done."""
        if self._records is None:
            return True
        return self._records.flush(timeout)

    def close(self, timeout: float = 5.0) -> bool:
        """Write queued ``usage_records`` rows and stop the writer thread.

        True when every queued row reached the writer's transaction within
        ``timeout``; rows left after that are logged and lost.
        """
        if self._records is None:
            return True
        return self._records.close(timeout)

    def _persist_ledger(
        self,
        day: str,
        ledger_scopes: tuple[tuple[str, str], ...],
        session_key: str,
        incremental_cost: float,
    ) -> None:
        """Write one turn's spend into the durable ledger.

        All four upserts share one connection and one transaction: this runs
        on the turn hot path and sqlite3 is synchronous, so every extra
        connect/commit is event-loop time. A failure here is logged and
        swallowed — the in-process mirror still holds the spend, and
        ``get_spend`` takes the larger of the two, so a dropped write costs
        durability across a restart but never retires a live ceiling.
        """
        if not self._ledger_db_path:
            return
        conn = self._connect(self._ledger_db_path)
        try:
            with conn:
                conn.executemany(
                    """
                    INSERT INTO spend_ledger (day, scope_kind, scope_id, cost_usd)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(day, scope_kind, scope_id) DO UPDATE SET
                        cost_usd = cost_usd + excluded.cost_usd
                    """,
                    [
                        (day, scope_kind, scope_id, incremental_cost)
                        for scope_kind, scope_id in ledger_scopes
                    ],
                )
                conn.execute(
                    """
                    INSERT INTO session_spend (session_key, cost_usd)
                    VALUES (?, ?)
                    ON CONFLICT(session_key) DO UPDATE SET
                        cost_usd = cost_usd + excluded.cost_usd
                    """,
                    (session_key, incremental_cost),
                )
        except Exception as e:
            log.warning("usage_tracker.ledger_write_failed", error=str(e))
        finally:
            conn.close()

    def get(self, session_key: str) -> SessionUsage | None:
        """Return accumulated usage for a session, or None."""
        return self._sessions.get(session_key)

    def start_session_over(self, session_key: str) -> None:
        """Count the session's totals from zero: it was reset or deleted.

        What it spent still counts toward its ceiling.
        """
        spent = self.get_effective_session_cost(session_key)
        if spent > 0.0:
            self._session_spend[session_key] = spent
        self._sessions.discard(session_key)
        self._scopes.discard_session(session_key)

    def session_checkpoint(self, session_key: str) -> SessionUsage | None:
        """Return an immutable-enough copy for later per-turn delta accounting."""
        usage = self._sessions.get(session_key)
        if usage is None:
            return None
        return _clone_session_usage(usage)

    def get_scope(self, session_key: str, scope_key: str) -> SessionUsage | None:
        """Return accumulated usage for a session within one attribution scope."""
        return self._scopes.get((session_key, scope_key))

    def session_snapshot(self, session_key: str) -> SessionTotalsSnapshot | None:
        """Return the current SessionTotalsSnapshot for *session_key*, or None if unknown."""
        usage = self._sessions.get(session_key)
        if usage is None:
            return None
        return SessionTotalsSnapshot.from_session(usage)

    def session_delta_snapshot(
        self,
        session_key: str,
        checkpoint: SessionUsage | None,
    ) -> SessionTotalsSnapshot | None:
        """Return usage added since *checkpoint*.

        Cost is computed from per-model deltas instead of subtracting two
        session totals, because a later provider-billed call can change a
        model's aggregate cost source from estimate to billed.
        """
        usage = self._sessions.get(session_key)
        if usage is None:
            return None
        input_tokens = usage.input_tokens - (checkpoint.input_tokens if checkpoint else 0)
        output_tokens = usage.output_tokens - (checkpoint.output_tokens if checkpoint else 0)
        cache_read_tokens = usage.cache_read_tokens - (
            checkpoint.cache_read_tokens if checkpoint else 0
        )
        cache_write_tokens = usage.cache_write_tokens - (
            checkpoint.cache_write_tokens if checkpoint else 0
        )
        billed_cost = usage.billed_cost - (checkpoint.billed_cost if checkpoint else 0.0)
        cost_usd = 0.0

        if usage._per_model:
            before_models = checkpoint._per_model if checkpoint and checkpoint._per_model else {}
            for usage_key, mu in usage._per_model.items():
                before = before_models.get(usage_key) if before_models else None
                delta_input = mu.input_tokens - (before.input_tokens if before else 0)
                delta_output = mu.output_tokens - (before.output_tokens if before else 0)
                delta_cache_read = mu.cache_read_tokens - (
                    before.cache_read_tokens if before else 0
                )
                delta_billed = mu.billed_cost - (before.billed_cost if before else 0.0)
                if delta_input or delta_output or delta_cache_read or delta_billed:
                    if delta_billed > 0.0:
                        cost_usd += delta_billed
                    else:
                        cost_usd += max(0.0, mu.cost - (before.cost if before else 0.0))
        elif billed_cost > 0.0:
            cost_usd = billed_cost
        else:
            cost_usd = _estimate_cost(
                usage.model_id,
                usage.provider_id,
                input_tokens=max(0, input_tokens),
                output_tokens=max(0, output_tokens),
                cache_read_tokens=max(0, cache_read_tokens),
                cache_write_tokens=max(0, cache_write_tokens),
            )

        return SessionTotalsSnapshot(
            input_tokens=max(0, input_tokens),
            output_tokens=max(0, output_tokens),
            cache_read_tokens=max(0, cache_read_tokens),
            cache_write_tokens=max(0, cache_write_tokens),
            cost_usd=max(0.0, cost_usd),
            billed_cost=max(0.0, billed_cost),
        )

    def get_cost(self, session_key: str) -> float:
        """Return accumulated cost in USD for a session."""
        usage = self._sessions.get(session_key)
        if usage is None:
            return 0.0
        return usage.cost

    def format_usage(self, session_key: str) -> str:
        """Human-readable usage summary for a session."""
        usage = self._sessions.get(session_key)
        if usage is None:
            return "Tokens: 0 in / 0 out | Cost: $0.00"
        return (
            f"Tokens: {usage.input_tokens:,} in / {usage.output_tokens:,} out "
            f"| Cost: ${usage.cost:,.4f}"
        )

    def total_cost(self) -> float:
        """Sum of costs across all sessions."""
        return sum(u.cost for u in self._sessions.values())

    def all_sessions(self) -> dict[str, SessionUsage]:
        """Return all tracked sessions."""
        return dict(self._sessions)

    def query_usage(
        self,
        *,
        start_date: str | None = None,
        end_date: str | None = None,
        agent_id: str | None = None,
        channel_type: str | None = None,
        tool_name: str | None = None,
        skill: str | None = None,
        session_key: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Grouped usage rows, most recent first; every row when no *limit*."""
        rows, _truncated, _total = self._query_usage_page(
            start_date=start_date,
            end_date=end_date,
            agent_id=agent_id,
            channel_type=channel_type,
            tool_name=tool_name,
            skill=skill,
            session_key=session_key,
            limit=limit,
        )
        return rows

    def query_usage_page(
        self,
        *,
        limit: int,
        start_date: str | None = None,
        end_date: str | None = None,
        agent_id: str | None = None,
        channel_type: str | None = None,
        tool_name: str | None = None,
        skill: str | None = None,
        session_key: str | None = None,
    ) -> UsageCostPage:
        """At most *limit* grouped rows, whether more matched, and their total cost.

        The total covers every matching row, not just the ones returned, so a
        capped answer never understates the spend.
        """
        return self._query_usage_page(
            start_date=start_date,
            end_date=end_date,
            agent_id=agent_id,
            channel_type=channel_type,
            tool_name=tool_name,
            skill=skill,
            session_key=session_key,
            limit=limit,
        )

    def _query_usage_page(
        self,
        *,
        start_date: str | None = None,
        end_date: str | None = None,
        agent_id: str | None = None,
        channel_type: str | None = None,
        tool_name: str | None = None,
        skill: str | None = None,
        session_key: str | None = None,
        limit: int | None = None,
    ) -> UsageCostPage:
        if limit is not None and (
            isinstance(limit, bool) or not isinstance(limit, int) or limit < 1
        ):
            raise ValueError("limit must be a positive integer")
        if not self._db_path:
            rows = self._query_in_memory(
                start_date=start_date,
                end_date=end_date,
                agent_id=agent_id,
                channel_type=channel_type,
                tool_name=tool_name,
                skill=skill,
                session_key=session_key,
            )
            total = sum(float(row["costUsd"] or 0.0) for row in rows)
            if limit is None:
                return UsageCostPage(rows, False, total)
            return UsageCostPage(rows[:limit], len(rows) > limit, total)

        clauses = []
        params: list[Any] = []

        if start_date:
            try:
                dt = datetime.strptime(start_date, "%Y-%m-%d")
                ts = int(dt.replace(tzinfo=UTC).timestamp() * 1000)
                clauses.append("created_at >= ?")
                params.append(ts)
            except ValueError:
                pass

        if end_date:
            try:
                dt = datetime.strptime(end_date, "%Y-%m-%d")
                ts = int((dt.replace(tzinfo=UTC).timestamp() + 86400) * 1000) - 1
                clauses.append("created_at <= ?")
                params.append(ts)
            except ValueError:
                pass

        if agent_id:
            clauses.append("agent_id = ?")
            params.append(agent_id)

        if channel_type:
            clauses.append("channel_type = ?")
            params.append(channel_type)

        if tool_name:
            clauses.append("tool_name = ?")
            params.append(tool_name)

        if skill:
            clauses.append("skill = ?")
            params.append(skill)

        if session_key:
            clauses.append("session_key = ?")
            params.append(session_key)

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        # One row per session, model and attribution, like the in-memory
        # path: the table holds a row per model call, and a long-lived
        # gateway would otherwise answer with every call it ever made.
        # The window sums ride along so a capped page still knows the total
        # cost and row count of every group that matched, in one query.
        grouped = f"""
            SELECT session_key, agent_id, channel_type, tool_name, skill,
                   model, provider, SUM(input_tokens) AS input_tokens,
                   SUM(output_tokens) AS output_tokens,
                   SUM(cache_read_tokens) AS cache_read_tokens,
                   SUM(cache_write_tokens) AS cache_write_tokens,
                   SUM({_EFFECTIVE_COST_SQL}) AS cost_usd,
                   SUM(billed_cost_usd) AS billed_cost_usd,
                   MAX(created_at) AS last_at, SUM(cost_usd) AS estimated_cost_usd
            FROM usage_records
            {where}
            GROUP BY session_key, agent_id, channel_type, tool_name, skill, model, provider
        """
        if limit is None:
            sql = f"SELECT * FROM ({grouped}) ORDER BY last_at DESC"
        else:
            sql = f"""
                SELECT *, SUM(cost_usd) OVER () AS total_cost,
                       COUNT(*) OVER () AS row_count
                FROM ({grouped})
                ORDER BY last_at DESC
                LIMIT ?
            """
            params = [*params, limit]

        self.flush_records(timeout=1.0)
        try:
            raw = self._read_records(lambda conn: conn.execute(sql, params).fetchall())
        except Exception as e:
            log.warning("usage_tracker.query_failed", error=str(e))
            return UsageCostPage([], False, 0.0)
        rows = [
            {
                "sessionKey": r[0],
                "agentId": r[1],
                "channelType": r[2],
                "toolName": r[3],
                "skill": r[4],
                "model": r[5],
                "provider": r[6],
                "inputTokens": r[7],
                "outputTokens": r[8],
                "cacheReadTokens": r[9],
                "cacheWriteTokens": r[10],
                "costUsd": r[11],
                "billedCostUsd": r[12],
                "createdAt": r[13],
                "estimatedCostUsd": r[14],
            }
            for r in raw
        ]
        if limit is None or not raw:
            total = sum(float(row["costUsd"] or 0.0) for row in rows)
            return UsageCostPage(rows, False, total)
        return UsageCostPage(rows, int(raw[0][16]) > limit, float(raw[0][15] or 0.0))

    def recorded_since(self) -> int | None:
        """When the first ``usage_records`` row was written (epoch ms); None while empty.

        None without a ``db_path`` too. A database error is raised, not read
        as an empty history: callers fall back to lifetime totals on None.
        The one exception is a corrupt file, which is moved aside: the new
        file it is replaced with is an empty history.
        """
        if not self._db_path:
            return None
        self.flush_records(timeout=1.0)
        (first,) = self._read_records(
            lambda conn: conn.execute("SELECT MIN(created_at) FROM usage_records").fetchone()
        )
        return int(first) if first is not None else None

    def _ledger_spend(self) -> dict[int, float]:
        """The gateway's spend per UTC day (its first millisecond), from the budget ledger."""
        if not self._ledger_db_path:
            return {}
        try:
            conn = self._connect(self._ledger_db_path)
            try:
                rows = conn.execute(
                    "SELECT day, cost_usd FROM spend_ledger "
                    "WHERE scope_kind = 'gateway' AND scope_id = 'global'"
                ).fetchall()
            finally:
                conn.close()
            return {self._date_bounds_ms(day, None)[0]: float(cost) for day, cost in rows}
        except Exception as e:  # noqa: BLE001 - only a hint about gaps; the history still answers
            log.warning("usage_tracker.ledger_query_failed", error=str(e))
            return {}

    def _settled_ledger_spend(self) -> dict[int, float]:
        """:py:meth:`_ledger_spend` that the rows on file can be held against.

        Read before the queue is flushed, so a call made meanwhile can only add
        a row. Empty when rows are still waiting: they are not lost.
        """
        spend = self._ledger_spend()
        return spend if self.flush_records(timeout=1.0) else {}

    @staticmethod
    def _unrecorded_utc_days(
        conn: sqlite3.Connection, spend: Mapping[int, float], low_ms: int, high_ms: int
    ) -> list[int]:
        """The UTC days (first millisecond) touching the window with more spend than rows.

        The budget ledger is a file of its own that versions without this
        history write too, so spend it has and the rows do not is a call that
        was never recorded. Only days after the one with the first row count:
        that one may have begun before the history did, or be cut by the
        retention.
        """
        days = [day for day in sorted(spend) if low_ms - _UTC_DAY_MS < day < high_ms]
        if not days:
            return []
        (since,) = conn.execute("SELECT MIN(created_at) FROM usage_records").fetchone()
        if since is None:
            return []
        lost = []
        for day in days:
            if day < since:
                continue
            # The ledger takes its day just before the row takes its time, so a
            # call at midnight may have its row in the first moments of the next.
            (recorded,) = conn.execute(
                f"SELECT SUM({_EFFECTIVE_COST_SQL}) FROM usage_records "
                "WHERE created_at >= ? AND created_at < ?",
                (day, day + _UTC_DAY_MS + 60_000),
            ).fetchone()
            if spend[day] > float(recorded or 0.0) + _LEDGER_SLACK_USD:
                lost.append(day)
        return lost

    def missed_calls(self, *, start_date: str | None = None, end_date: str | None = None) -> bool:
        """Whether a call made in the range (UTC days, as in ``query_usage``) has its row lost.

        Only the time of a lost row is kept, so this cannot be narrowed to a
        session, agent, channel, tool or skill. A day the budget ledger has more
        spend for than the rows counts too (:py:meth:`_unrecorded_utc_days`).
        False without a ``db_path``.
        """
        if self._records is None:
            return False
        low_ms, last_ms = self._date_bounds_ms(start_date, end_date)
        high_ms = last_ms + 1
        spend = self._settled_ledger_spend()
        # Taken before the file is read: one saved in between is then in both.
        unsaved = self._records.missed_slots()
        if any(low_ms <= slot * _DAY_SLOT_MS < high_ms for slot in unsaved):
            return True

        def read(conn: sqlite3.Connection) -> bool:
            if _saved_missed_slots(conn, low_ms, high_ms):
                return True
            days = self._unrecorded_utc_days(conn, spend, low_ms, high_ms)
            return any(low_ms <= day < high_ms for day in days)

        return bool(self._read_records(read))

    def daily_usage(self, *, start: date, end: date, tz: tzinfo) -> dict[str, Any] | None:
        """Usage from ``usage_records`` for ``start``..``end``, days cut at midnight in ``tz``.

        None when this tracker keeps no history (no ``db_path``). Every day of
        the range is listed, zero when nothing was recorded on it. Cost is the
        provider-billed figure where a call had one and the pricing-table
        estimate otherwise. ``recordedSince`` is the first row still kept:
        usage from before it was never recorded per call, so it cannot be
        placed on a day.

        A day's ``missedCalls`` is true when a call was made on it whose row
        was lost (a failed write, a full queue): with no rows either, its
        zeros mean "not recorded", not "no calls"; with some, they are too low.
        It is also true for calls only the budget ledger knows of, such as those
        an older version made after a downgrade. The ledger has only the UTC day
        of a call. In another zone two local days share it, and a day is marked
        only when nothing was recorded on it: its zero cannot be vouched for.

        ``agents`` splits the same window by the agent each call ran under,
        costliest first (then most calls, then agent id). Its token, call and
        cost sums add up to ``totals`` (cost up to the 6-decimal rounding of
        each row); ``sessions`` counts distinct sessions per agent, so a
        session with rows under two agent ids counts under both. A row with
        no agent id (written by an older build, or by hand) is grouped under
        ``UNATTRIBUTED_AGENT_ID`` (``""``) rather than dropped.
        """
        if not self._db_path:
            return None
        low_ms, high_ms = _local_day_bounds_ms(start, end, tz)
        window = "WHERE created_at >= ? AND created_at < ?"

        def day_of(slot: int) -> str:
            return datetime.fromtimestamp(slot * _DAY_SLOT_MS / 1000, tz).date().isoformat()

        def read(conn: sqlite3.Connection) -> dict[str, Any]:
            # Built per attempt: a read that meets a corrupt file runs again.
            per_day: dict[str, list[float]] = {}
            day = start
            while day <= end:
                per_day[day.isoformat()] = [0, 0, 0, 0, 0.0, 0]
                day += timedelta(days=1)
            for slot, *sums in conn.execute(
                f"SELECT created_at / ? AS slot, {_SUM_COLUMNS} FROM usage_records "
                f"{window} GROUP BY slot",
                (_DAY_SLOT_MS, low_ms, high_ms),
            ):
                bucket = per_day.get(day_of(slot))
                if bucket is None:  # pragma: no cover - the window keeps rows in range
                    continue
                for index, value in enumerate(sums):
                    bucket[index] += value or 0
            models = [
                {"model": model or "", "provider": provider or "", **_usage_sums(tuple(sums))}
                | {"sessions": int(sessions or 0)}
                for model, provider, *sums, sessions in conn.execute(
                    f"SELECT model, provider, {_SUM_COLUMNS}, COUNT(DISTINCT session_key) "
                    f"FROM usage_records {window} GROUP BY model, provider "
                    "ORDER BY SUM(" + _EFFECTIVE_COST_SQL + ") DESC, COUNT(*) DESC",
                    (low_ms, high_ms),
                )
            ]
            agents = [
                {"agentId": agent_id, **_usage_sums(tuple(sums))} | {"sessions": int(sessions or 0)}
                for agent_id, *sums, sessions in conn.execute(
                    f"SELECT {_AGENT_KEY_SQL} AS agent, {_SUM_COLUMNS}, "
                    f"COUNT(DISTINCT session_key) FROM usage_records {window} GROUP BY agent "
                    "ORDER BY SUM(" + _EFFECTIVE_COST_SQL + ") DESC, COUNT(*) DESC, agent",
                    (low_ms, high_ms),
                )
            ]
            *total_sums, sessions = conn.execute(
                f"SELECT {_SUM_COLUMNS}, COUNT(DISTINCT session_key) FROM usage_records {window}",
                (low_ms, high_ms),
            ).fetchone()
            (recorded_since,) = conn.execute("SELECT MIN(created_at) FROM usage_records").fetchone()
            missed = {day_of(slot) for slot in unsaved}
            missed.update(day_of(slot) for slot in _saved_missed_slots(conn, low_ms, high_ms))
            for utc_day in self._unrecorded_utc_days(conn, spend, low_ms, high_ms):
                first = day_of(utc_day // _DAY_SLOT_MS)
                last = day_of((utc_day + _UTC_DAY_MS - 1) // _DAY_SLOT_MS)
                # The other local day may be the one it was lost on, so a day with
                # rows is marked only when it holds the whole UTC day.
                missed.update(
                    key
                    for key in {first, last}
                    if key in per_day and (first == last or not per_day[key][-1])
                )
            return {
                "days": [
                    {"date": key, **_usage_sums(tuple(sums)), "missedCalls": key in missed}
                    for key, sums in per_day.items()
                ],
                "models": models,
                "agents": agents,
                "totals": {**_usage_sums(tuple(total_sums)), "sessions": int(sessions or 0)},
                "recordedSince": int(recorded_since) if recorded_since is not None else None,
                "rangeStartMs": low_ms,
                "rangeEndMs": high_ms,
            }

        spend = self._settled_ledger_spend()
        # Taken before the file is read: one saved in between is then in both.
        unsaved = self._records.missed_slots() if self._records is not None else set()
        return self._read_records(read)

    @staticmethod
    def _date_bounds_ms(start_date: str | None, end_date: str | None) -> tuple[int, int]:
        """The [start, end] millisecond window the date filters describe.

        Same reading as the SQL path: a start date begins at its midnight UTC and an end
        date runs to the last millisecond of that day. An unparsable date is ignored
        there, so it is ignored here too.
        """
        low, high = 0, 2**63 - 1
        if start_date:
            try:
                dt = datetime.strptime(start_date, "%Y-%m-%d")
                low = int(dt.replace(tzinfo=UTC).timestamp() * 1000)
            except ValueError:
                pass
        if end_date:
            try:
                dt = datetime.strptime(end_date, "%Y-%m-%d")
                high = int((dt.replace(tzinfo=UTC).timestamp() + 86400) * 1000) - 1
            except ValueError:
                pass
        return low, high

    def _query_in_memory(self, **kwargs) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        # In-memory rows are per-model turn totals; none of them is attributed to a tool,
        # so a tool_name filter selects nothing rather than everything (#3034).
        if kwargs.get("tool_name"):
            return rows
        low_ms, high_ms = self._date_bounds_ms(kwargs.get("start_date"), kwargs.get("end_date"))
        created_at = int(time.time() * 1000)
        if not (low_ms <= created_at <= high_ms):
            return rows
        for session_key, usage in self._sessions.items():
            agent_id, channel = self.get_session_scope(session_key)
            if kwargs.get("agent_id") and kwargs["agent_id"] != agent_id:
                continue
            if kwargs.get("channel_type") and kwargs["channel_type"] != channel:
                continue
            if kwargs.get("session_key") and kwargs["session_key"] != session_key:
                continue
            skill = self._session_active_skill.get(session_key)
            if kwargs.get("skill") and kwargs["skill"] != skill:
                continue

            for model_key, mu in (usage._per_model or {}).items():
                provider_id, model_id = model_key
                rows.append(
                    {
                        "sessionKey": session_key,
                        "agentId": agent_id,
                        "channelType": channel,
                        "toolName": None,
                        "skill": skill,
                        "model": model_id,
                        "provider": provider_id,
                        "inputTokens": mu.input_tokens,
                        "outputTokens": mu.output_tokens,
                        "cacheReadTokens": mu.cache_read_tokens,
                        "cacheWriteTokens": mu.cache_write_tokens,
                        "costUsd": mu.cost,
                        "billedCostUsd": mu.billed_cost,
                        "createdAt": created_at,
                    }
                )
        return rows
