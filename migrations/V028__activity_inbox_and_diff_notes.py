"""V028 - ``activity_reads`` and ``session_diff_notes``.

``activity_reads``: which "needs you" inbox items the operator marked read
(``agentos.gateway.activity_inbox``), one row per item id, shared by every
client. Items that still need an answer (approvals, questions) are never
stored here.

``session_diff_notes``: the operator's line notes on a session's changes,
one JSON list per session (``sessions.diff_notes.get`` / ``.set``).

``agentos.session.storage`` also creates both tables on connect
(``CREATE TABLE IF NOT EXISTS``, same DDL).
"""

from __future__ import annotations

from yoyo import step

__depends__: set[str] = {"V027__subagent_wakes_to_turn_deliveries"}

CREATE_ACTIVITY_READS = """
CREATE TABLE IF NOT EXISTS activity_reads (
    item_id TEXT PRIMARY KEY,
    read_at INTEGER NOT NULL
)
"""

CREATE_SESSION_DIFF_NOTES = """
CREATE TABLE IF NOT EXISTS session_diff_notes (
    session_key TEXT PRIMARY KEY,
    notes TEXT NOT NULL DEFAULT '[]',
    updated_at INTEGER NOT NULL
)
"""


def apply_step(conn) -> None:
    cursor = conn.cursor()
    cursor.execute(CREATE_ACTIVITY_READS)
    cursor.execute(CREATE_SESSION_DIFF_NOTES)


def rollback_step(conn) -> None:
    cursor = conn.cursor()
    cursor.execute("DROP TABLE IF EXISTS session_diff_notes")
    cursor.execute("DROP TABLE IF EXISTS activity_reads")


steps = [step(apply_step, rollback_step)]
