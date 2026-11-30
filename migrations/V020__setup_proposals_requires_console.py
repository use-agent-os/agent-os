"""V020 - ``setup_proposals.requires_console``.

Marks a proposal only the console may decide: an agent changing its own access
or routing (``agentos.agents.setup_ops.requires_console``). Rows filed before
this migration default to 0 and keep the content hash they were shown, since
``requiresConsole`` is part of the hash only when true.

``agentos.session.storage`` also adds the column on connect (guarded by
``PRAGMA table_info``).
"""

from __future__ import annotations

from yoyo import step

__depends__: set[str] = {"V019__setup_proposals"}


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
    if _table_exists(conn, "setup_proposals") and not _has_column(
        conn, "setup_proposals", "requires_console"
    ):
        conn.cursor().execute(
            "ALTER TABLE setup_proposals ADD COLUMN requires_console INTEGER NOT NULL DEFAULT 0"
        )


def rollback_step(conn) -> None:
    # Left in place, as V016 leaves ``pinned_at``: DROP COLUMN rewrites the table.
    return None


steps = [step(apply_step, rollback_step)]
