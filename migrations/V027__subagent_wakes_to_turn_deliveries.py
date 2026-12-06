"""V027 - the wakes of spawn groups move to ``turn_deliveries``.

A spawn group's wake of its parent session used to be a row of
``subagent_wakes``. It is now a delivery like any other between sessions: a
``turn_deliveries`` row of kind ``subagent_wake``
(``agentos.gateway.subagent_wakes`` on ``agentos.session_messaging.outbox``).

This copies every row over, whatever its state. The unfinished ones
(``awaiting``, ``pending``, and ``dropped`` only while the parent's turn is
being recovered) are wakes still owed; the finished ones are what keeps a
group from waking its parent a second time.

Copying is ``INSERT OR IGNORE`` on the id derived from the group: a row
already copied is left as it stands, so applying this twice changes nothing,
and neither does a wake that moved on in between.

``subagent_wakes`` is kept, untouched and no longer read. Rolling this
migration back writes the wakes back to it as they stand by then, and takes
them out of ``turn_deliveries``.
"""

from __future__ import annotations

import json

from yoyo import step

__depends__: set[str] = {"V026__peer_conversations"}

KIND = "subagent_wake"
PREFIX = f"{KIND}:"


def _table_exists(conn, table: str) -> bool:
    cur = conn.cursor()
    cur.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,))
    return cur.fetchone() is not None


def _json(text, default):
    try:
        value = json.loads(text) if text else default
    except (TypeError, ValueError):
        return default
    return value if isinstance(value, type(default)) else default


def apply_step(conn) -> None:
    if not (_table_exists(conn, "subagent_wakes") and _table_exists(conn, "turn_deliveries")):
        return
    cur = conn.cursor()
    cur.execute(
        "SELECT group_key, parent_session_key, parent_task_id, state, message, provenance, "
        "payloads, attempts, next_attempt_at, reason, last_error, created_at, updated_at "
        "FROM subagent_wakes"
    )
    for (
        group_key,
        parent,
        parent_task_id,
        state,
        message,
        provenance,
        payloads,
        attempts,
        next_attempt_at,
        reason,
        last_error,
        created_at,
        updated_at,
    ) in cur.fetchall():
        payload = {
            "message": message or "",
            "provenance": _json(provenance, {}),
            "payloads": _json(payloads, []),
        }
        # A wake already written keeps its age limit: it counts from then.
        staged_at = created_at if state in ("pending", "delivered") else None
        conn.cursor().execute(
            "INSERT OR IGNORE INTO turn_deliveries ("
            "delivery_id, kind, source_session_key, source_task_id, dest_session_key, "
            "dest_session_id, dest_task_id, state, payload, attempts, next_attempt_at, "
            "reason, last_error, lease_owner, staged_at, created_at, updated_at"
            ") VALUES (?, ?, ?, ?, ?, NULL, NULL, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?)",
            (
                PREFIX + group_key,
                KIND,
                parent,
                parent_task_id,
                parent,
                state,
                json.dumps(payload, ensure_ascii=False),
                attempts or 0,
                next_attempt_at or 0,
                reason,
                last_error,
                staged_at,
                created_at,
                updated_at,
            ),
        )


def rollback_step(conn) -> None:
    if not (_table_exists(conn, "subagent_wakes") and _table_exists(conn, "turn_deliveries")):
        return
    cur = conn.cursor()
    cur.execute(
        "SELECT delivery_id, dest_session_key, source_task_id, state, payload, attempts, "
        "next_attempt_at, reason, last_error, created_at, updated_at "
        "FROM turn_deliveries WHERE kind = ?",
        (KIND,),
    )
    for (
        delivery_id,
        parent,
        parent_task_id,
        state,
        payload,
        attempts,
        next_attempt_at,
        reason,
        last_error,
        created_at,
        updated_at,
    ) in cur.fetchall():
        wake = _json(payload, {})
        conn.cursor().execute(
            "INSERT OR REPLACE INTO subagent_wakes ("
            "group_key, parent_session_key, parent_task_id, state, message, provenance, "
            "payloads, attempts, next_attempt_at, reason, last_error, created_at, updated_at"
            ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                str(delivery_id).removeprefix(PREFIX),
                parent,
                parent_task_id,
                state,
                str(wake.get("message") or ""),
                json.dumps(wake.get("provenance") or {}, ensure_ascii=False),
                json.dumps(wake.get("payloads") or [], ensure_ascii=False),
                attempts or 0,
                next_attempt_at or 0,
                reason,
                last_error,
                created_at,
                updated_at,
            ),
        )
    conn.cursor().execute("DELETE FROM turn_deliveries WHERE kind = ?", (KIND,))


steps = [step(apply_step, rollback_step)]
