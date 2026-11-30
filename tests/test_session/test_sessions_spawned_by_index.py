"""The ``sessions(spawned_by, created_at)`` index ``sessions.children`` reads with."""

from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path
from unittest.mock import patch

from agentos.session.storage import SessionStorage

INDEX = "idx_sessions_spawned_by"


def _load_migration():
    path = Path(__file__).resolve().parents[2] / "migrations" / "V018__sessions_spawned_by_index.py"
    spec = importlib.util.spec_from_file_location("v018_sessions_spawned_by_index", path)
    assert spec is not None
    assert spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    with patch("yoyo.step", lambda apply, rollback: (apply, rollback)):
        spec.loader.exec_module(migration)
    return migration


def test_v018_adds_the_index_idempotently_and_rolls_back() -> None:
    migration = _load_migration()
    assert migration.__depends__ == {"V017__session_goals"}
    conn = sqlite3.connect(":memory:")
    try:
        conn.execute(
            "CREATE TABLE sessions (session_key TEXT PRIMARY KEY, spawned_by TEXT, "
            "created_at INTEGER)"
        )
        migration.apply_step(conn)
        migration.apply_step(conn)
        names = {row[1] for row in conn.execute("PRAGMA index_list(sessions)").fetchall()}
        assert INDEX in names
        migration.rollback_step(conn)
        names = {row[1] for row in conn.execute("PRAGMA index_list(sessions)").fetchall()}
        assert INDEX not in names
    finally:
        conn.close()


def test_v018_is_a_no_op_without_a_sessions_table() -> None:
    migration = _load_migration()
    conn = sqlite3.connect(":memory:")
    try:
        migration.apply_step(conn)
        migration.rollback_step(conn)
    finally:
        conn.close()


async def test_storage_creates_the_index_and_the_child_query_uses_it() -> None:
    storage = SessionStorage(":memory:")
    await storage.connect()
    try:
        async with storage.conn.execute("PRAGMA index_list(sessions)") as cur:
            assert INDEX in {row[1] for row in await cur.fetchall()}
        sql = (
            "EXPLAIN QUERY PLAN SELECT * FROM sessions WHERE spawned_by = ? "
            "ORDER BY created_at ASC, session_key ASC LIMIT ? OFFSET ?"
        )
        async with storage.conn.execute(sql, ("agent:main:p", 10, 0)) as cur:
            plan = " ".join(str(row[-1]) for row in await cur.fetchall())
        assert INDEX in plan
    finally:
        await storage.close()
