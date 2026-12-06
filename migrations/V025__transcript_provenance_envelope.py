"""V025 - ``provenance_envelope``: the versioned provenance record of an input row.

A transcript row says where its input came from in five ``provenance_*``
columns. A message from another session carries more than they hold (who
asked, in which exchange, where the answer goes; see
``agentos.session_messaging.envelope``), and the next kind of provenance will
carry something else again. This one JSON column keeps the record whole,
whatever its kind, so a new field needs no migration. The five columns stay
what older readers filter on.

Rows written before the column keep ``NULL``. ``agentos.session.storage`` also
adds the column on connect.
"""

from __future__ import annotations

from yoyo import step

__depends__: set[str] = {"V024__session_lifecycle"}

TABLES = ("transcript_entries", "compacted_transcript_entries")
COLUMN = "provenance_envelope"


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
