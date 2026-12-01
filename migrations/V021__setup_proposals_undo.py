"""V021 - ``setup_proposals.kind``, ``revert_of`` and ``reverted_by``.

An applied proposal can be undone: the undo is itself a proposal (``kind = 'revert'``)
linked to the original by ``revert_of``, and the original records ``reverted_by`` once the
undo is applied. Existing rows are plain proposals (``kind`` defaults to ``'proposal'``) and
keep the content hash they were shown, since a revert's link is part of the hash only when
set.

``agentos.session.storage`` also adds the columns on connect (guarded by ``PRAGMA table_info``).
"""

from __future__ import annotations

from yoyo import step

__depends__: set[str] = {"V020__setup_proposals_requires_console"}

COLUMNS = (
    ("kind", "kind TEXT NOT NULL DEFAULT 'proposal'"),
    ("revert_of", "revert_of TEXT"),
    ("reverted_by", "reverted_by TEXT"),
)


def _table_exists(conn, table: str) -> bool:
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,))
    return cur.fetchone() is not None


def _columns(conn, table: str) -> set[str]:
    cur = conn.cursor()
    cur.execute(f"PRAGMA table_info({table})")
    return {row[1] for row in cur.fetchall()}


def apply_step(conn) -> None:
    if not _table_exists(conn, "setup_proposals"):
        return
    present = _columns(conn, "setup_proposals")
    cur = conn.cursor()
    for name, ddl in COLUMNS:
        if name not in present:
            cur.execute(f"ALTER TABLE setup_proposals ADD COLUMN {ddl}")
    cur.execute(
        "CREATE INDEX IF NOT EXISTS idx_setup_proposals_revert_of ON setup_proposals(revert_of)"
    )


def rollback_step(conn) -> None:
    # Columns stay, as V016 leaves ``pinned_at``: DROP COLUMN rewrites the table.
    conn.cursor().execute("DROP INDEX IF EXISTS idx_setup_proposals_revert_of")


steps = [step(apply_step, rollback_step)]
