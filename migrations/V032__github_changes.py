"""V032 - ``work_changes``.

One row per attempt at changing the code for a GitHub ticket
(``agentos.work.change``). A partial unique index allows one live change per
ticket, so two runs can never both offer one for review.

``agentos.session.storage`` also creates the table on connect
(``agentos.session.work_change_tables``, same DDL). Rolling back drops it and
leaves the tables of V031 alone.
"""

from __future__ import annotations

from yoyo import step

__depends__: set[str] = {"V031__github_work"}

CREATE_WORK_CHANGES = """
CREATE TABLE IF NOT EXISTS work_changes (
    ticket_id TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    state TEXT NOT NULL,
    state_reason TEXT,
    base_branch TEXT,
    base_sha TEXT,
    parent_sha TEXT,
    commit_sha TEXT,
    head_owner TEXT,
    head_owner_id INTEGER,
    head_repo TEXT,
    branch TEXT,
    title TEXT,
    body TEXT,
    reply TEXT,
    commit_message TEXT,
    summary TEXT,
    files_json TEXT NOT NULL DEFAULT '[]',
    check_state TEXT,
    check_json TEXT,
    check_output TEXT,
    digest TEXT,
    approved_digest TEXT,
    approved_at_ms INTEGER,
    approved_by TEXT,
    pushed_at_ms INTEGER,
    pull_number INTEGER,
    pull_url TEXT,
    created_at_ms INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL,
    PRIMARY KEY (ticket_id, attempt)
)
"""

CREATE_IDX_WORK_CHANGES_LIVE = """
CREATE UNIQUE INDEX IF NOT EXISTS idx_work_changes_live
ON work_changes(ticket_id)
WHERE state IN ('writing','ready','approved')
"""

STATEMENTS = (CREATE_WORK_CHANGES, CREATE_IDX_WORK_CHANGES_LIVE)


def apply_step(conn) -> None:
    cursor = conn.cursor()
    for statement in STATEMENTS:
        cursor.execute(statement)


def rollback_step(conn) -> None:
    conn.cursor().execute("DROP TABLE IF EXISTS work_changes")


steps = [step(apply_step, rollback_step)]
