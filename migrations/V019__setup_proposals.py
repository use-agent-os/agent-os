"""V019 - setup proposals an agent filed for the operator to approve.

One row per proposal (``agentos.gateway.setup_proposals``): the typed
operations, the config diff and risk notes computed when it was filed, the
requesting agent and session, the base config revision and content hash an
approval must present, the TTL, and the decision and result. A proposal never
writes config by itself; the operator's approval applies it through the agent
registry.

``agentos.session.storage`` also creates the table on connect
(``CREATE TABLE IF NOT EXISTS``, same DDL).
"""

from __future__ import annotations

from yoyo import step

__depends__: set[str] = {"V018__sessions_spawned_by_index"}

CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS setup_proposals (
    id TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'pending',
    summary TEXT NOT NULL,
    operations TEXT NOT NULL DEFAULT '[]',
    changes TEXT NOT NULL DEFAULT '[]',
    risks TEXT NOT NULL DEFAULT '[]',
    affected TEXT NOT NULL DEFAULT '{}',
    requester TEXT NOT NULL DEFAULT '{}',
    requester_agent_id TEXT NOT NULL DEFAULT '',
    requires_console INTEGER NOT NULL DEFAULT 0,
    base_revision TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL,
    decided_at INTEGER,
    decided_by TEXT,
    result TEXT,
    updated_at INTEGER NOT NULL
)
"""
CREATE_INDEX = (
    "CREATE INDEX IF NOT EXISTS idx_setup_proposals_status "
    "ON setup_proposals(requester_agent_id, status, expires_at)"
)


def apply_step(conn) -> None:
    cur = conn.cursor()
    cur.execute(CREATE_TABLE)
    cur.execute(CREATE_INDEX)


def rollback_step(conn) -> None:
    cur = conn.cursor()
    cur.execute("DROP INDEX IF EXISTS idx_setup_proposals_status")
    cur.execute("DROP TABLE IF EXISTS setup_proposals")


steps = [step(apply_step, rollback_step)]
