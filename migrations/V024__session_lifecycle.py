"""V024 - ``sessions.lifecycle``: whether a session still takes messages.

``status`` records how a session's latest run ended and flips with every
turn, so it cannot say whether the session is over: a chat is ``done`` after
each reply and still open. ``lifecycle`` says it: ``open`` (takes a new
message whatever its status), ``archived`` (put away) or ``closed`` (ended for
good: ``subagents kill``, a cascade from its parent).

Backfill: before the column, ``status='killed'`` on a spawned session was the
only mark of one ended for good, so those rows become ``closed``. Every other
row is ``open``; a killed root session was a stopped turn and takes messages
again.

``agentos.session.storage`` also adds the column on connect, with the same
backfill.
"""

from __future__ import annotations

from yoyo import step

__depends__: set[str] = {"V023__turn_deliveries"}

BACKFILL = (
    "UPDATE sessions SET lifecycle = 'closed' "
    "WHERE status = 'killed' AND spawned_by IS NOT NULL AND spawned_by != ''"
)


def _table_exists(conn, table: str) -> bool:
    cur = conn.cursor()
    cur.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table,),
    )
    return cur.fetchone() is not None


def _has_column(conn, table: str, column: str) -> bool:
    cur = conn.cursor()
    cur.execute(f"PRAGMA table_info({table})")
    return any(row[1] == column for row in cur.fetchall())


def apply_step(conn) -> None:
    if not _table_exists(conn, "sessions") or _has_column(conn, "sessions", "lifecycle"):
        return
    cur = conn.cursor()
    cur.execute("ALTER TABLE sessions ADD COLUMN lifecycle TEXT NOT NULL DEFAULT 'open'")
    if _has_column(conn, "sessions", "status") and _has_column(conn, "sessions", "spawned_by"):
        cur.execute(BACKFILL)


def rollback_step(conn) -> None:
    # Left in place, as V016 leaves ``pinned_at``: prior code ignores the
    # column, and DROP COLUMN rewrites the table.
    return None


steps = [step(apply_step, rollback_step)]
