"""V026 (``activity_reads``, ``session_diff_notes``) on a database from before it.

Migrations already merged are never edited: V026 adds two tables, and the
storage creates them on connect too, so a gateway database in the schema
before V026 (rows and all) upgrades either way without losing a row.
"""

from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path
from unittest.mock import patch

from agentos.session.storage import SessionStorage

MIGRATIONS = Path(__file__).resolve().parents[2] / "migrations"
NEW_TABLES = {"activity_reads", "session_diff_notes"}


def _load_v026():
    spec = importlib.util.spec_from_file_location(
        "v026_activity_inbox_and_diff_notes",
        MIGRATIONS / "V026__activity_inbox_and_diff_notes.py",
    )
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    with patch("yoyo.step", lambda apply, rollback: (apply, rollback)):
        spec.loader.exec_module(migration)
    return migration


def _tables(path: Path) -> set[str]:
    conn = sqlite3.connect(path)
    try:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()


async def _database_before_v026(path: Path) -> None:
    """Today's schema less the two new tables, with a session and a remembered console."""
    store = SessionStorage(str(path))
    await store.connect()
    await store.close()
    conn = sqlite3.connect(path)
    try:
        for table in NEW_TABLES:
            conn.execute(f"DROP TABLE {table}")
        conn.execute(
            "INSERT INTO sessions (session_key, session_id, created_at, updated_at, status) "
            "VALUES ('agent:main:webchat:owner', 's1', 1, 2, 'running')"
        )
        conn.execute("INSERT INTO operator_proofs VALUES ('p1', 'digest', 'laptop', 1, 2, 3)")
        conn.commit()
    finally:
        conn.close()
    assert not NEW_TABLES & _tables(path)


def test_v026_follows_v025_and_adds_its_tables_once() -> None:
    migration = _load_v026()
    assert migration.__depends__ == {"V025__transcript_provenance_envelope"}
    conn = sqlite3.connect(":memory:")
    try:
        migration.apply_step(conn)
        migration.apply_step(conn)
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert NEW_TABLES <= names
        migration.rollback_step(conn)
        names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert not NEW_TABLES & names
    finally:
        conn.close()


async def test_v026_upgrades_a_database_with_rows(tmp_path: Path) -> None:
    path = tmp_path / "sessions.db"
    await _database_before_v026(path)
    conn = sqlite3.connect(path)
    try:
        _load_v026().apply_step(conn)
        conn.commit()
    finally:
        conn.close()
    assert NEW_TABLES <= _tables(path)

    store = SessionStorage(str(path))
    await store.connect()
    try:
        assert (await store.get_session("agent:main:webchat:owner")) is not None
        assert [p["id"] for p in await store.list_operator_proofs()] == ["p1"]
        await store.set_diff_notes("agent:main:webchat:owner", "[]", 5)
        assert await store.get_diff_notes("agent:main:webchat:owner") == ("[]", 5)
        assert await store.mark_activity_read(["child:x:1"], read_at=9) == 1
        assert await store.list_activity_reads(["child:x:1", "cron:y"]) == {"child:x:1"}
    finally:
        await store.close()


async def test_connect_creates_the_tables_on_a_database_before_v026(tmp_path: Path) -> None:
    path = tmp_path / "sessions.db"
    await _database_before_v026(path)
    store = SessionStorage(str(path))
    await store.connect()
    try:
        assert (await store.get_session("agent:main:webchat:owner")) is not None
        assert await store.get_diff_notes("agent:main:webchat:owner") is None
        # Marks older than the retention are dropped on the next write.
        await store.mark_activity_read(["child:old:1"], read_at=1)
        await store.mark_activity_read(["child:new:2"], read_at=100, forget_before=50)
        assert await store.list_activity_reads(["child:old:1", "child:new:2"]) == {"child:new:2"}
    finally:
        await store.close()
    assert NEW_TABLES <= _tables(path)
