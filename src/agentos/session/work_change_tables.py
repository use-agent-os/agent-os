"""The table of changes asked for in GitHub issues (``agentos.work.change``).

``work_changes`` holds one row per attempt at changing the code for a ticket:
its state, the commits and where they go, the texts that become public, how
the check ended, and which digest the owner approved. The partial unique index
allows one live change per ticket. The changed lines are not in it: they are
read from the two commits when somebody looks.

Same DDL as ``migrations/V032__github_changes.py``. The statements that read
and write the table are in ``agentos.gateway.work_change_store``.
"""

from __future__ import annotations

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

WORK_CHANGE_DDL: tuple[str, ...] = (CREATE_WORK_CHANGES, CREATE_IDX_WORK_CHANGES_LIVE)
