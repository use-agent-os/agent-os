"""V031 - ``work_sources``, ``work_events``, ``work_tickets`` and ``work_replies``.

GitHub work (``agentos.work``): where reading a repository's comments stands,
one row per comment that was decided, one row per ticket and one per reply that
was posted. An event's id is its primary key and a partial unique index allows
one open ticket per thread, so reading the same comment twice cannot start work
twice.

``agentos.session.storage`` also creates the tables on connect
(``agentos.session.work_tables``, same DDL). Rolling back drops them.
"""

from __future__ import annotations

from yoyo import step

__depends__: set[str] = {"V030__transcript_idempotency_key"}

CREATE_WORK_SOURCES = """
CREATE TABLE IF NOT EXISTS work_sources (
    source TEXT PRIMARY KEY,
    account_id INTEGER,
    account_login TEXT,
    repo TEXT,
    cursors_json TEXT NOT NULL DEFAULT '{}',
    last_ok_ms INTEGER,
    last_error TEXT,
    failures INTEGER NOT NULL DEFAULT 0,
    paused_until_ms INTEGER,
    updated_at_ms INTEGER NOT NULL
)
"""

CREATE_WORK_EVENTS = """
CREATE TABLE IF NOT EXISTS work_events (
    event_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    thread_key TEXT NOT NULL,
    kind TEXT NOT NULL,
    actor_id INTEGER,
    actor_login TEXT NOT NULL DEFAULT '',
    mentioned INTEGER NOT NULL DEFAULT 0,
    text TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    created_at_ms INTEGER NOT NULL,
    received_at_ms INTEGER NOT NULL,
    decision TEXT NOT NULL,
    reason TEXT NOT NULL,
    policy_version TEXT NOT NULL,
    ticket_id TEXT,
    attempt INTEGER
)
"""

CREATE_IDX_WORK_EVENTS_RECEIVED = """
CREATE INDEX IF NOT EXISTS idx_work_events_received
ON work_events(received_at_ms)
"""

CREATE_IDX_WORK_EVENTS_TICKET = """
CREATE INDEX IF NOT EXISTS idx_work_events_ticket
ON work_events(ticket_id, received_at_ms)
"""

CREATE_IDX_WORK_EVENTS_REQUESTS = """
CREATE INDEX IF NOT EXISTS idx_work_events_requests
ON work_events(source, received_at_ms)
WHERE mentioned = 1 AND ticket_id IS NOT NULL
"""

CREATE_IDX_WORK_EVENTS_THREAD = """
CREATE INDEX IF NOT EXISTS idx_work_events_thread
ON work_events(thread_key, created_at_ms)
"""

CREATE_WORK_TICKETS = """
CREATE TABLE IF NOT EXISTS work_tickets (
    ticket_id TEXT PRIMARY KEY,
    source TEXT NOT NULL,
    thread_key TEXT NOT NULL,
    repo TEXT NOT NULL,
    number INTEGER NOT NULL,
    is_pull INTEGER NOT NULL DEFAULT 0,
    title TEXT NOT NULL DEFAULT '',
    url TEXT NOT NULL DEFAULT '',
    stage TEXT NOT NULL,
    stage_reason TEXT,
    origin_event_id TEXT NOT NULL UNIQUE,
    grant_json TEXT NOT NULL DEFAULT '{}',
    agent_id TEXT NOT NULL,
    session_key TEXT,
    attempt INTEGER NOT NULL DEFAULT 0,
    tries INTEGER NOT NULL DEFAULT 0,
    answer_text TEXT,
    reply_url TEXT,
    created_at_ms INTEGER NOT NULL,
    updated_at_ms INTEGER NOT NULL,
    ended_at_ms INTEGER,
    ended_by TEXT
)
"""

CREATE_IDX_WORK_TICKETS_OPEN = """
CREATE UNIQUE INDEX IF NOT EXISTS idx_work_tickets_open
ON work_tickets(source, thread_key)
WHERE ended_at_ms IS NULL
"""

CREATE_IDX_WORK_TICKETS_STAGE = """
CREATE INDEX IF NOT EXISTS idx_work_tickets_stage
ON work_tickets(stage, updated_at_ms)
WHERE ended_at_ms IS NULL
"""

CREATE_IDX_WORK_TICKETS_CREATED = """
CREATE INDEX IF NOT EXISTS idx_work_tickets_created
ON work_tickets(created_at_ms)
"""

CREATE_IDX_WORK_TICKETS_STAGE_CREATED = """
CREATE INDEX IF NOT EXISTS idx_work_tickets_stage_created
ON work_tickets(stage, created_at_ms)
"""

CREATE_IDX_WORK_TICKETS_THREAD = """
CREATE INDEX IF NOT EXISTS idx_work_tickets_thread
ON work_tickets(thread_key, ended_at_ms)
"""

CREATE_WORK_REPLIES = """
CREATE TABLE IF NOT EXISTS work_replies (
    ticket_id TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    thread_key TEXT NOT NULL,
    body TEXT NOT NULL,
    url TEXT NOT NULL,
    posted_at_ms INTEGER NOT NULL,
    PRIMARY KEY (ticket_id, attempt)
)
"""

CREATE_IDX_WORK_REPLIES_THREAD = """
CREATE INDEX IF NOT EXISTS idx_work_replies_thread
ON work_replies(thread_key, posted_at_ms)
"""

STATEMENTS = (
    CREATE_WORK_SOURCES,
    CREATE_WORK_EVENTS,
    CREATE_IDX_WORK_EVENTS_RECEIVED,
    CREATE_IDX_WORK_EVENTS_TICKET,
    CREATE_IDX_WORK_EVENTS_REQUESTS,
    CREATE_IDX_WORK_EVENTS_THREAD,
    CREATE_WORK_TICKETS,
    CREATE_IDX_WORK_TICKETS_OPEN,
    CREATE_IDX_WORK_TICKETS_STAGE,
    CREATE_IDX_WORK_TICKETS_CREATED,
    CREATE_IDX_WORK_TICKETS_STAGE_CREATED,
    CREATE_IDX_WORK_TICKETS_THREAD,
    CREATE_WORK_REPLIES,
    CREATE_IDX_WORK_REPLIES_THREAD,
)


def apply_step(conn) -> None:
    cursor = conn.cursor()
    for statement in STATEMENTS:
        cursor.execute(statement)


def rollback_step(conn) -> None:
    cursor = conn.cursor()
    for table in ("work_replies", "work_tickets", "work_events", "work_sources"):
        cursor.execute(f"DROP TABLE IF EXISTS {table}")


steps = [step(apply_step, rollback_step)]
