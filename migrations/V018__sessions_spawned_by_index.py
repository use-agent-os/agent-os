"""V018 - index for a parent's children.

Adds ``idx_sessions_spawned_by`` on ``sessions(spawned_by, created_at)``: the
``sessions.children`` RPC lists one parent's children in spawn order, and a
console polls it while children run. No data changes.

``agentos.session.storage`` also creates the index on connect (same DDL).
"""

from __future__ import annotations

from yoyo import step

__depends__: set[str] = {"V017__session_goals"}

CREATE_INDEX = (
    "CREATE INDEX IF NOT EXISTS idx_sessions_spawned_by ON sessions(spawned_by, created_at)"
)


def _table_exists(conn, table: str) -> bool:
    cur = conn.cursor()
    cur.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (table,),
    )
    return cur.fetchone() is not None


def _columns(conn, table: str) -> set[str]:
    cur = conn.cursor()
    cur.execute(f"PRAGMA table_info({table})")
    return {row[1] for row in cur.fetchall()}


def apply_step(conn) -> None:
    if _table_exists(conn, "sessions") and {"spawned_by", "created_at"} <= _columns(
        conn, "sessions"
    ):
        conn.cursor().execute(CREATE_INDEX)


def rollback_step(conn) -> None:
    conn.cursor().execute("DROP INDEX IF EXISTS idx_sessions_spawned_by")


steps = [step(apply_step, rollback_step)]
