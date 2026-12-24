"""V030 - ``idempotency_key``: the ``chat.send`` key on the user row.

A client mints an idempotency key per message so a retry is safe, but the
key was only recorded on the turn's task. ``chat.history`` therefore could
not echo it, and the client matched its optimistic message to the stored
user row by text alone (#3869). This column keeps the key on the row it
produced so history can return it and the match is exact.

Rows written before the column keep ``NULL``. ``agentos.session.storage``
also adds the column on connect.
"""

from __future__ import annotations

from yoyo import step

__depends__: set[str] = {"V029__retire_projects"}

TABLES = ("transcript_entries", "compacted_transcript_entries")
COLUMN = "idempotency_key"


def _table_exists(conn, table: str) -> bool:
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,))
    return cur.fetchone() is not None


def _has_column(conn, table: str, column: str) -> bool:
    cur = conn.cursor()
    cur.execute(f"PRAGMA table_info({table})")
    return any(row[1] == column for row in cur.fetchall())


def _sqlite_version(conn) -> tuple[int, int, int]:
    cur = conn.cursor()
    cur.execute("SELECT sqlite_version()")
    parts = (cur.fetchone()[0].split(".") + ["0", "0"])[:3]
    return (int(parts[0]), int(parts[1]), int(parts[2]))


def apply_step(conn) -> None:
    for table in TABLES:
        if _table_exists(conn, table) and not _has_column(conn, table, COLUMN):
            conn.cursor().execute(f"ALTER TABLE {table} ADD COLUMN {COLUMN} TEXT")


def rollback_step(conn) -> None:
    if _sqlite_version(conn) < (3, 35, 0):
        return
    for table in TABLES:
        if _table_exists(conn, table) and _has_column(conn, table, COLUMN):
            conn.cursor().execute(f"ALTER TABLE {table} DROP COLUMN {COLUMN}")


steps = [step(apply_step, rollback_step)]
