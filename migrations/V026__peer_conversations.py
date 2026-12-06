"""V026 - ``peer_conversations``: how many messages an exchange between sessions holds.

One session's message to another starts an exchange (``conversation_id`` in
``agentos.session_messaging.envelope``); every message sent from a turn of
that exchange belongs to it. ``[session_access] max_exchange_messages`` caps
the total, and the count must survive a restart to mean anything: a fan-out
that restarts the gateway half way would start from zero again.

``agentos.session.storage`` creates the same table on connect.
"""

from __future__ import annotations

from yoyo import step

__depends__: set[str] = {"V025__transcript_provenance_envelope"}

CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS peer_conversations (
    conversation_id TEXT PRIMARY KEY,
    messages INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL
)
"""


def apply_step(conn) -> None:
    conn.cursor().execute(CREATE_TABLE)


def rollback_step(conn) -> None:
    conn.cursor().execute("DROP TABLE IF EXISTS peer_conversations")


steps = [step(apply_step, rollback_step)]
