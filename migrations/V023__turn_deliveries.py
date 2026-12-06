"""V023 - ``turn_deliveries``: the durable outbox of results owed to another session.

One row per delivery (``agentos.session_messaging.outbox``): a turn on
``source_session_key`` produced something that ``dest_session_key`` must be
handed, exactly once and across restarts. ``kind`` names the client that owns
the row; the columns are the same for every kind, so a new client needs no
migration. A row is ``awaiting`` while the result does not exist yet,
``pending`` once it does and until the destination accepted it, then
``delivered``; ``claimed`` when the waiter took the result itself, and
``dropped`` when delivery was given up on or must not happen. ``staged_at`` is
when the result was written (the age limit counts from there, not from when
the row was first recorded); while a sender holds a pending row,
``next_attempt_at`` is when its hold lapses and ``lease_owner`` the process
holding it.

``agentos.session.storage`` also creates the table on connect
(``CREATE TABLE IF NOT EXISTS``, same DDL).
"""

from __future__ import annotations

from yoyo import step

__depends__: set[str] = {"V022__operator_proofs"}

CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS turn_deliveries (
    delivery_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    source_session_key TEXT NOT NULL,
    source_task_id TEXT,
    dest_session_key TEXT NOT NULL,
    dest_session_id TEXT,
    dest_task_id TEXT,
    state TEXT NOT NULL DEFAULT 'pending',
    payload TEXT NOT NULL DEFAULT '{}',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_attempt_at INTEGER NOT NULL DEFAULT 0,
    reason TEXT,
    last_error TEXT,
    lease_owner TEXT,
    staged_at INTEGER,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
)
"""
CREATE_INDEX_DUE = (
    "CREATE INDEX IF NOT EXISTS idx_turn_deliveries_due "
    "ON turn_deliveries(kind, state, next_attempt_at)"
)
CREATE_INDEX_SOURCE = (
    "CREATE INDEX IF NOT EXISTS idx_turn_deliveries_source ON turn_deliveries(kind, source_task_id)"
)
CREATE_INDEX_DEST = (
    "CREATE INDEX IF NOT EXISTS idx_turn_deliveries_dest "
    "ON turn_deliveries(kind, dest_session_key, state)"
)


def apply_step(conn) -> None:
    cur = conn.cursor()
    cur.execute(CREATE_TABLE)
    cur.execute(CREATE_INDEX_DUE)
    cur.execute(CREATE_INDEX_SOURCE)
    cur.execute(CREATE_INDEX_DEST)


def rollback_step(conn) -> None:
    conn.cursor().execute("DROP TABLE IF EXISTS turn_deliveries")


steps = [step(apply_step, rollback_step)]
