"""V022 - ``operator_proofs``: the browsers the operator unlocked and the gateway remembers.

One row per remembered console (``agentos.gateway.operator_proofs``). Only the SHA-256 of the
proof is stored, never the proof; ``expires_at`` slides forward every time the proof is
presented. ``agentos.session.storage`` also creates the table on connect
(``CREATE TABLE IF NOT EXISTS``, same DDL).
"""

from __future__ import annotations

from yoyo import step

__depends__: set[str] = {"V021__setup_proposals_undo"}

CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS operator_proofs (
    id TEXT PRIMARY KEY,
    digest TEXT NOT NULL UNIQUE,
    label TEXT NOT NULL DEFAULT '',
    created_at INTEGER NOT NULL,
    last_used_at INTEGER NOT NULL,
    expires_at INTEGER NOT NULL
)
"""


def apply_step(conn) -> None:
    conn.cursor().execute(CREATE_TABLE)


def rollback_step(conn) -> None:
    conn.cursor().execute("DROP TABLE IF EXISTS operator_proofs")


steps = [step(apply_step, rollback_step)]
