"""V017 - session goals.

One row per session that has a goal (``agentos.goals``): the goal record as a
JSON blob, keyed by session key. Rows are removed with their session.

``agentos.session.storage`` also creates the table on connect
(``CREATE TABLE IF NOT EXISTS``, same DDL).
"""

from __future__ import annotations

from yoyo import step

__depends__: set[str] = {"V016__session_pinned_at"}

CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS session_goals (
    session_key TEXT PRIMARY KEY,
    goal TEXT NOT NULL,
    updated_at INTEGER NOT NULL
)
"""


def apply_step(conn) -> None:
    conn.cursor().execute(CREATE_TABLE)


def rollback_step(conn) -> None:
    conn.cursor().execute("DROP TABLE IF EXISTS session_goals")


steps = [step(apply_step, rollback_step)]
